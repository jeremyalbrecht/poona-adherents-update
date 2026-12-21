# poona-adherents-update

Knative Python function that scrapes the [Poona](https://poona.ffbad.org) FFBAD member management platform and writes the licensee export into the database of [Augny Badminton](https://augny-badminton.fr)'s cashier app (Supabase Postgres, schema owned by `augny-cashier`).

## How it works

An HTTP trigger fires `handle()`, which runs the full scrape-and-sync pipeline:

1. **Login** — parses the Poona login form, auto-solves the anti-robot captcha, and submits credentials. If valid session cookies are stored in Google Cloud Secret Manager, the login step is skipped.
2. **Captcha solving** — deobfuscates Poona's inline JS to extract option images and tokens, OCRs each image with [rapidocr-onnxruntime](https://github.com/RapidAI/RapidOCR), then uses GPT-4o vision to pick the correct answer.
3. **Export** — selects the configured export template and UTF-8 CSV format, triggers async generation, and downloads the file.
4. **Sync** (`function/db.py`), one transaction:
   - each licensee is **upserted into `members` by licence** (normalised like the app: `07000001` → `7000001`): name, birth date, sex when the export has one. A member with no licence yet whose name matches gets the licence instead of a duplicate.
   - the **e-mail is only filled when none is on file**, never overwritten — it is the member's login, and an admin's access to the treasurer pages. A difference is reported in `email_differs`.
   - each gets **this season's `memberships` row** under its tarif (`membership_types`, created if new). The app's roster is the latest season with memberships. The season row is created if missing, as « Ouvrir l'exercice » does.
   - nothing is deleted: a member Poona no longer lists is reported in `missing_from_export`.

   Responds with a JSON report. **`?dry_run=1`** does everything and commits nothing. Only `CORS_ALLOWED_ORIGINS` (default `https://cashier.augny-badminton.fr`) may read the report from a browser; an `OPTIONS` preflight never starts a run.

## Environment variables

| Variable | Purpose |
|---|---|
| `POONA_USERNAME` / `POONA_PASSWORD` | Login credentials |
| `POONA_SECRET_NAME` | Google Cloud Secret Manager secret holding session cookies |
| `POONA_EXPORT_TEMPLATE_ID` | Export template ID (default `26292`) |
| `DATABASE_URL` | The cashier's Supabase Postgres, **session pooler** (port 5432), as the app's `NUXT_DATABASE_URL` |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Service account JSON, for Secret Manager (session cookies) |
| `CORS_ALLOWED_ORIGINS` | Pages allowed to read the report (default `https://cashier.augny-badminton.fr`) |
| `OPENAI_API_KEY` | GPT-4o vision for captcha solving |

All secrets are injected at runtime via `func.yaml` from the `update-poona-secrets` Kubernetes secret.

## Development

```bash
# Install dependencies
pip install -e .

# Run locally (outside container)
func run --builder=host

# Run tests — the database tests run against the cashier's real migrations,
# served by ../augny-cashier/e2e/fake-db.mjs (needs node and that checkout's
# node_modules; skipped otherwise, CASHIER_REPO overrides the path)
pytest tests/

# Run a single test
pytest tests/test_func.py::test_login_submits_credentials_and_captcha
```

## Deployment

```bash
# Build and push container image
kn func deploy --image docker.io/jeremyalbrecht/update-poona:latest --push=false --remote=false --build=false
```

## License

MIT
