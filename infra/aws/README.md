# Hecate on AWS

The deployed batch runs daily at **04:00 Asia/Singapore** in **ap-southeast-2 (Sydney)**. Your PC can be off.

## Deployed services

- EventBridge Scheduler starts `hecate-prod-daily` on ECS Fargate.
- One container runs extraction, dbt models and tests, refreshes vector embeddings, launches and waits for the forecast job, then creates a database backup in sequence.
- Sunday batches perform the dbt full refresh within the same job.
- Aurora PostgreSQL Express stores the warehouse. The free plan requires Express configuration, which uses IAM authentication and a TLS internet gateway rather than a private VPC database/password.
- Database capacity is 0-1 ACU and auto-pauses after 900 seconds without connections.
- The private S3 export bucket stores compressed, restorable PostgreSQL dumps.
- Valkey Serverless stores persistent repository embeddings for semantic retrieval. It uses IAM authentication and TLS, so no cache password is stored.
- A separate on-demand Fargate task runs the TimesFM forecast workload; it is invoked by the daily batch and is not an always-on service.
- Lambda and API Gateway host the public Hecate web/API endpoint. Cognito protects questions and warehouse views; the generated owner sign-in is stored only in the `hecate-prod-owner-login` Secrets Manager secret.
- A separate public-read S3 bucket (`public_snapshot_url` output) holds only the public `snapshot/` files; see [Public snapshot](#public-snapshot). When configured, the same files also go to a Cloudflare R2 bucket on `hecate.mashironlabs.com`; see [Public snapshot on Cloudflare R2](#public-snapshot-on-cloudflare-r2).
- Secrets Manager stores source credentials. ECS gets scoped access to the warehouse and export bucket.
- CloudWatch Logs retains job output for 30 days.
- A separate private, encrypted, versioned S3 bucket stores Terraform state with native S3 locking.

No always-on Fargate service, ALB, NAT gateway, or local scheduler is required. Embeddings, forecasts, and the protected RAG API are enabled in this deployment.

## Migration and verification

The local database was restored on 2026-10-14 and counts matched before any new collection:

| Table | Rows |
| --- | ---: |
| raw_repositories | 2,358 |
| repository_snapshots | 139,752 |
| social_mentions | 5,625 |
| repository_forecasts | 5,610 |
| rag_evaluations | 15 |

The initial AWS batch loaded 2,000 source records with no source failures, passed all 63 dbt checks, and uploaded a fresh S3 backup. New snapshots and mentions then increased the cloud warehouse counts. The old Windows daily run and local run-check tasks are disabled; local data is retained for rollback.

Migration dump: `migration/hecate-20261014.dump` in the export bucket.

## Infrastructure changes

Use the helper from the repository root. It exports temporary credentials from your named AWS login profile for Terraform's older AWS provider, without writing credentials to disk.

```powershell
aws login --profile hecate --region ap-southeast-2
.\infra\aws\terraform.ps1 -TerraformArgs @('init','-backend-config=backend.hcl')
.\infra\aws\terraform.ps1 -TerraformArgs @('plan')
.\infra\aws\terraform.ps1 -TerraformArgs @('apply')
```

`terraform.tfvars` is ignored. `backend.hcl` identifies this deployment's existing state bucket. Use different backend settings and resource names for a separate environment.

Express creation is not supported by the pinned Terraform provider: `bootstrap-database.ps1` creates the Express cluster idempotently and prepares the empty Hecate database. Terraform reads that cluster as a data source; Terraform destroy therefore does not delete the warehouse. Deletion protection is enabled on Aurora.

## Build and publish

Build from the repository root. The batch image is separate from the existing local Dockerfile.

```powershell
docker build -f infra/aws/Dockerfile -t <repository-url>:<unique-tag> .
aws ecr get-login-password --profile hecate --region ap-southeast-2 |
  docker login --username AWS --password-stdin <registry>
docker push <repository-url>:<unique-tag>
```

ECR tags are immutable. Set `pipeline_image` in the ignored tfvars file to the new tag, then apply Terraform. Application keys remain outside Terraform state; update the existing Secrets Manager secret directly. Do not include .env, dump files, state, or credentials in an image or Git.

## Run manually

```powershell
aws ecs run-task --profile hecate --region ap-southeast-2 --cluster hecate-prod --launch-type FARGATE --task-definition hecate-prod-daily --network-configuration 'awsvpcConfiguration={subnets=[subnet-03615a7e12d81cd56,subnet-03a868f8a201d64bc],securityGroups=[sg-056cf3645aac15a10],assignPublicIp=ENABLED}'
```

Task overrides can run `python aws_batch.py --backup-only` or `--verify`. To restore into an **empty** warehouse, use `--restore-key backups/<dump-name>.dump`. Restore refuses an existing warehouse and runs in one transaction.

The runner waits for Aurora to resume, refreshes IAM tokens before child processes, holds a database advisory lock to reject overlapping runs, and attempts a backup even if a pipeline/dbt stage fails. Failures return a nonzero task exit code. Scheduler retries task dispatch failures, not a running container's application failure; inspect CloudWatch and ECS stopped-task exit codes.

## Public snapshot

The last step of the daily batch (after dbt and the forecast task) runs `snapshot.py` (copied into the image as `aws_snapshot.py`). It reads a consistent, read-only warehouse snapshot, with a 15-second timeout per query, then writes four files to the public bucket:

- `snapshot/weekly-growth.svg`: stars gained over 7 and 30 days, top star gainers and highest momentum across the tracked set.
- `snapshot/summary.json`: counts of repositories, snapshot days and mentions, star gains, the data date and the date generated.
- `snapshot/index.html`: a self-contained dashboard with change highlights, freshness, source and language coverage, popularity, downloads, momentum, daily growth, project drilldowns and forecast performance. Embedded JavaScript applies search, source, language, minimum-history and growth-window filters before ranking. The page works offline and includes static fallback tables.
- `snapshot/dashboard.json`: versioned structured data for the dashboard sections, with an exact UTC generation timestamp. Existing SVG and summary JSON contracts remain unchanged.

Only explicitly selected statistics on public repositories and packages are published. Public forecast statistics are read directly from the warehouse; no protected API endpoint is invoked. Run history, job errors, mention text, secrets, private questions, evaluations, token usage and spend are not read or written. Untracked URLs are limited to supported public project hosts, with query strings and fragments removed. The bucket policy allows anonymous `s3:GetObject` on `snapshot/*` only; the task role may `s3:PutObject` there and nothing else. The private exports bucket (backups) is unchanged. No credentials are needed anywhere outside AWS.

Rankings are bounded to 20 rows, source coverage to 20 sources, and daily history to 90 days across eight languages (at most 720 rows). Daily gains compare each project's adjacent calendar-day snapshots before aggregation, so new projects do not create artificial growth spikes. Missing history is not zero; missing sections show an explicit empty state. Generation time, growth observation dates, source extraction timestamps and forecast dates remain separate. Dashboard HTML is uploaded last and embeds its own displayed data; companion JSON files are independent downloads, not an atomic multi-object snapshot. A failed export retains the previous HTML, whose generation timestamp makes its age visible.

Filters search up to 5,000 projects. Individual star histories cover up to 60 growth leaders over the last 90 days. Filtered language history uses that same subset. Warehouse-wide language history remains available in the export. Momentum compares the previous successful export's observation date through a short Valkey history. The first export establishes a baseline, and retries on the same date keep the prior comparison.

Forecast performance compares stored 7- and 30-day predictions with exact target-date star observations over the latest 90-day forecast window. It shows mean absolute error against a no-change baseline, observed P10–P90 interval coverage, and separate counts for pending, suppressed, invalid and missing outcomes. Both errors use the same matched observations. No model rerun is required.

The step is fail-soft: it has a 5-minute timeout, and any error is logged as `Public snapshot skipped` without failing the batch. It is skipped when `HECATE_PUBLIC_BUCKET` is unset.

Rolling it out (requires deployment approval): build and push a new pipeline image, inspect the Terraform plan with the new `pipeline_image`, and apply only the expected image/task-definition changes. The existing public-prefix policy already permits these objects; no new service or broader access is needed. Let the next scheduled daily batch publish the dashboard; an optional manual batch requires separate approval because it runs extraction, embedding and forecasting workloads. Read the URLs from `terraform output public_snapshot_url`:

```text
<public_snapshot_url>/weekly-growth.svg
<public_snapshot_url>/summary.json
<public_snapshot_url>/index.html
<public_snapshot_url>/dashboard.json
```

Objects are served with `Cache-Control: max-age=3600`, and GitHub proxies and caches README images, so the embedded chart is hours behind the batch, not live. The bucket sets CORS `GET *` so a site can fetch `summary.json`. If the account ever enables S3 Block Public Access at account level, the policy will be rejected at apply time.

Local checks: `.venv/Scripts/python -m pytest tests/test_aws_snapshot.py tests/test_snapshot_dashboard.py tests/test_aws_batch.py`. Rendering and publishing functions accept fixture data and a mocked S3 client; these checks do not contact AWS or run the pipeline. The HTML also opens directly from a local file; links expect its three companion exports in the same directory.

## Public snapshot on Cloudflare R2

The same four files can also go to a Cloudflare R2 bucket served on `hecate.mashironlabs.com`, so the dashboard has a mashironlabs.com address and downloads cost nothing (R2 has no egress fees). The batch publishes to R2 and to the S3 bucket independently: one failing doesn't stop the other, and the step only fails (softly, as above) if both do. The S3 bucket can be removed once nothing links to it.

Once, in the Cloudflare dashboard:

1. **R2 Object Storage, Create bucket**: `hecate-public`, location Automatic, Standard storage.
2. In the bucket, **Settings, Custom Domains**: connect `hecate.mashironlabs.com`. Leave the r2.dev URL off.
3. **Settings, CORS Policy**: allow `GET` from any origin (`"AllowedOrigins": ["*"]`), as the S3 bucket does, so other sites can fetch `summary.json`.
4. **R2 Object Storage, Manage API tokens, Create API token**: permission **Object Read & Write**, applied to `hecate-public` only. Keep the Access Key ID and Secret Access Key, and note the account ID shown on the R2 overview page.

Then on AWS:

5. Add the keys to the existing API secret as two more fields, `r2_access_key_id` and `r2_secret_access_key` (Secrets Manager, `hecate-prod-api-credentials`, Retrieve secret value, Edit). They stay out of Terraform state, like the other application keys. The snapshot step reads them itself, so if they're missing it skips R2 and the rest of the batch runs as usual.
6. In the ignored tfvars set `r2_account_id`, `r2_public_bucket = "hecate-public"` and `public_dashboard_url = "https://hecate.mashironlabs.com/snapshot/index.html"`, build and push a new pipeline image (and web image, for the `/dashboard` redirect), and apply. Expected changes: the daily task definition and its scheduler target, and the web Lambda's environment.
7. After the next daily batch, check `https://hecate.mashironlabs.com/snapshot/index.html` and look for `Public snapshot published: r2://hecate-public/snapshot/` in CloudWatch.

The dashboard lives at `/snapshot/index.html`; R2 doesn't serve an index page for `/`. A Cloudflare redirect rule from `hecate.mashironlabs.com/` to that path is optional.

## Authenticated operations

Sign in on `web_url` and open **Operations dashboard**. The page reads `GET /operations/data` using the same Cognito access token as the question interface. API Gateway verifies the token. The Lambda rejects ID tokens and unauthenticated calls before accessing dependencies. Its read path uses a read-only warehouse connection and returns aggregate data with `Cache-Control: no-store`.

The view shows warehouse connectivity and extraction time, batch outcomes and phase durations, `/ask` request counts, context cache hits, input and output tokens, estimated model spend, and recent evaluation scores with their sample counts. Batch and usage history starts when the updated workloads run. The usage estimate covers instrumented `/ask` calls at the application's configured token rates. AWS infrastructure and other jobs have separate costs. Batch telemetry may be absent when a task is terminated before it can write its report.

Build the web image with `infra/aws/Dockerfile.rag` and set `web_image` to its immutable URI. Review the plan together with `pipeline_image`. The expected changes are the web image, Operations page and JWT API routes, daily task definition and its scheduler target. Both workloads reuse the existing private Valkey connection. Verify anonymous and signed-in reads after deployment, then let the next scheduled batch populate the new history.

## Costs and limits

The project is on the AWS free plan with credits; this does not make the deployment permanently free. Aurora Express is limited to 1 GB per cluster and one-day automated backup retention on this plan. Daily S3 backups retain the history independently and transition older objects to Standard-IA after 30 days.

Costs come from Fargate runtime/public IPv4, Aurora awake capacity/storage/I/O, S3, ECR image storage, Secrets Manager, and logs. Database resume and image download time are part of runtime. The earlier roughly $5 estimate is a target, not a fixed bill; actual runtime determines the monthly total.

Valkey Serverless in Sydney has a minimum storage charge of roughly US$7.37/month before requests. Embedding API usage and forecast Fargate runtime add variable costs. The public API uses `gpt-5-mini` with minimal reasoning and enforces a shared limit of 50 questions per UTC day, plus an API Gateway limit of 2 requests per second (burst 5). The UTC counter resets at 08:00 Singapore time. Scheduled embedding and forecast jobs do not use this question quota.

This is a request guardrail, not a billing hard cap. The account currently has no AWS Budget action or OpenAI project spend cap configured; add those before treating the deployment as financially bounded.

## Web access

The API is exposed through the Terraform `web_url` output. Public routes are limited to `/`, `/health`, and `/auth-config`. `/ask`, `/trending`, `/forecasts`, and `/evaluations` require a Cognito access token.

The browser page redirects to Cognito for sign-in. Retrieve the initial `owner` username and password from the `hecate-prod-owner-login` Secrets Manager secret, then change the password after the first sign-in. The browser stores only the short-lived access token; access and ID tokens expire after 15 minutes.
