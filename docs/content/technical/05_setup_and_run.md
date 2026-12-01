# 5. Setup and Run

## Prerequisites

- Python 3.12+ on `PATH`
- Git
- *(Optional)* Tesseract binary if you want OCR fallback for scanned docs
  - **Windows:** https://github.com/UB-Mannheim/tesseract/wiki
  - **macOS:** `brew install tesseract`
  - **Linux:** `sudo apt install tesseract-ocr`

## First-time setup

```
cd LegalAI
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate         # macOS / Linux
pip install -r requirements.txt
copy .env.example .env            # Windows
cp .env.example .env              # macOS / Linux
```

Edit `.env` and fill in:

```
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com/
AZURE_OPENAI_DEPLOYMENT=gpt-4o-mini
AZURE_OPENAI_EMBEDDING_DEPLOYMENT=text-embedding-3-large
```

## Run

```
python app.py
```

Open http://127.0.0.1:5000

## Generate the documentation PDFs

```
python docs/build_technical_doc.py
python docs/build_user_guide.py
```

Outputs:
- `docs/output/Catalyst_Legal_AI_Technical_Documentation.pdf`
- `docs/output/Catalyst_Legal_AI_User_Guide.pdf`

Both rebuild from `docs/content/*/*.md` and embed any images you drop into
`docs/assets/screenshots/` or `docs/assets/diagrams/`. Missing images render as
dashed placeholder boxes so the docs still build during development.
