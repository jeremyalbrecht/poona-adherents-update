# poona-adherents-update

Knative Python function that scrapes the [Poona](https://poona.ffbad.org) FFBAD member management platform and syncs the member export to a Google Sheet for [Augny Badminton](https://augny-badminton.fr).

## How it works

An HTTP trigger fires `handle()`, which runs the full scrape-and-sync pipeline:

1. **Login** — parses the Poona login form, auto-solves the anti-robot captcha, and submits credentials. If valid session cookies are stored in Google Cloud Secret Manager, the login step is skipped.
2. **Captcha solving** — deobfuscates Poona's inline JS to extract option images and tokens, OCRs each image with [rapidocr-onnxruntime](https://github.com/RapidAI/RapidOCR), then uses GPT-4o vision to pick the correct answer.
3. **Export** — selects the configured export template and UTF-8 CSV format, triggers async generation, and downloads the file.
4. **Sync** — clears the target Google Sheet tab and writes the CSV rows.

## Environment variables

| Variable | Purpose |
|---|---|
| `POONA_USERNAME` / `POONA_PASSWORD` | Login credentials |
| `POONA_SECRET_NAME` | Google Cloud Secret Manager secret holding session cookies |
| `POONA_EXPORT_TEMPLATE_ID` | Export template ID (default `26292`) |
| `GOOGLE_SHEETS_ID` | Target spreadsheet ID |
| `GOOGLE_SHEET_NAME` | Sheet tab name |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Full service account JSON payload |
| `OPENAI_API_KEY` | GPT-4o vision for captcha solving |

All secrets are injected at runtime via `func.yaml` from the `update-poona-secrets` Kubernetes secret.

## Development

```bash
# Install dependencies
pip install -e .

# Run locally (outside container)
func run --builder=host

# Run tests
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
