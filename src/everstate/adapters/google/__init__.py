"""Google Cloud adapters (install the `gcp` extra: `uv sync --extra gcp` in the clone).

    vertex   Vertex AI embeddings (gemini-embedding-001 / -2, text-embedding-005) and Gemini generation
             through the google-genai SDK; optional Gemini + Google Search researcher
    spanner  Spanner as the single system of record: memories with colocated exact (or ANN) vector
             search, the event log and the directory, all with read-write transactions

Credentials come from Application Default Credentials (ADC) everywhere.
"""
