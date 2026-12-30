from typing import Literal, Self
from uuid import UUID

from cryptography.fernet import Fernet
from pydantic import EmailStr, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.encryption import FileCipher


class ConfigError(RuntimeError):
    pass


class Settings(BaseSettings):
    # Every field must appear in .env.example (AC-FND-03).

    # L-0002
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["local", "dev", "prod", "test"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str = Field(min_length=1)
    redis_url: str = Field(min_length=1)
    qdrant_url: str = Field(min_length=1)
    neo4j_url: str = Field(min_length=1)
    neo4j_user: str = Field(min_length=1)
    neo4j_password: SecretStr = Field(min_length=1)
    # Spec 001 proposes 2 s; final value TBD - Requires confirmation.
    health_check_timeout_s: float = Field(default=2.0, gt=0)
    # Tracing is off unless both keys are set (FR-FND-06).
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "http://localhost:3000"
    # FR-TRC-01 (D-0094): dev-only; spans then carry document content, including raw PII.
    langfuse_trace_content: bool = False
    # OTel spans are exported only when an endpoint is set (FR-FND-13).
    otel_exporter_otlp_endpoint: str | None = None

    # Auth (spec 002, D-0033).
    jwt_secret: SecretStr
    access_token_minutes: int = Field(default=15, gt=0)
    refresh_token_days: int = Field(default=7, gt=0)
    # First Admin is seeded only when both are set (FR-AUTH-02).
    admin_email: EmailStr | None = None
    admin_password: SecretStr | None = None
    auth_lockout_threshold: int = Field(default=5, gt=0)
    auth_lockout_minutes: int = Field(default=15, gt=0)
    rate_limit_per_minute: int = Field(default=20, gt=0)
    login_rate_limit_per_minute: int = Field(default=10, gt=0)
    user_lookup_rate_per_min: int = Field(default=30, gt=0)  # NFR-ULK-01
    # Phase 1 serves one seeded tenant (D-0032).
    default_tenant_id: UUID = UUID("00000000-0000-0000-0000-000000000001")

    # Ingestion (spec 003, plan "Settings"). Secrets are SecretStr so they never reach logs
    # or reprs (NFR-ING-04).
    s3_endpoint_url: str = Field(min_length=1)
    s3_access_key: str = Field(min_length=1)
    s3_secret_key: SecretStr = Field(min_length=1)
    s3_bucket: str = Field(default="documents", min_length=1)
    # FR-ING-07: 50 MB upload cap.
    ingest_max_bytes: int = Field(default=50 * 1024 * 1024, gt=0)
    ingest_max_retries: int = Field(default=3, ge=0)
    clamav_host: str = Field(min_length=1)
    clamav_port: int = Field(default=3310, gt=0, lt=65536)
    # Drive connector is enabled only when client id, secret and redirect URI are all set;
    # then GDRIVE_TOKEN_KEY (Fernet) is required to encrypt refresh tokens at rest.
    gdrive_client_id: str | None = None
    gdrive_client_secret: SecretStr | None = None
    gdrive_redirect_uri: str | None = None
    gdrive_token_key: SecretStr | None = None
    gdrive_poll_minutes: int = Field(default=30, gt=0)
    # D-0056: where the OAuth callback sends the Admin's browser (`?gdrive=connected|error`).
    gdrive_connected_redirect_url: str = "/"

    # FR-PII-30: comma-separated base64 keys of 32 bytes for originals and review copies. The
    # first encrypts, all decrypt. A lost key means lost files.
    pii_data_keys: SecretStr | None = None
    # FR-PII-31: documents wait for a review before indexing; off until the pages exist.
    pii_review_enabled: bool = False
    # FR-PII-24: days a review may wait before a Dept Admin can approve it for the uploader.
    pii_review_overdue_days: int = Field(default=7, ge=1)
    # FR-PII-10, FR-PII-11: LLM questions per document, and the confidence a label needs.
    pii_llm_max_calls: int = Field(default=20, ge=0)
    pii_label_min_confidence: float = Field(default=0.7, gt=0, le=1)
    # NFR-PII-05: only after the measurement; until then an LLM label needs an admin.
    pii_llm_trusted: bool = False

    # Chunking and indexing (spec 004, plan "Settings", D-0062). D-0075: `local` embeds with
    # Qwen3-Embedding-0.6B on Ollama (OpenAI-compatible API at embed_base_url); `openai` needs
    # OPENAI_API_KEY, without it index jobs fail with a safe message (FR-CHK-08).
    embed_provider: Literal["local", "openai"] = "local"
    embed_base_url: str = Field(default="http://localhost:11434/v1", min_length=1)
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    embed_model: str = Field(default="qwen3-embedding:0.6b", min_length=1)
    embed_dim: int = Field(default=1024, gt=0)
    # NFR-CHK-03: inputs per embedding request.
    embed_batch: int = Field(default=100, gt=0, le=2048)
    # Spec 013: prefix of the per-department collections (`<prefix>_<department id>`); the bare
    # name is the pre-department collection read by the one-off migration (FR-ACC-17).
    qdrant_collection: str = Field(default="chunks", min_length=1)
    # FR-ACC-06 / NFR-ACC-03: membership and department cache; never above 30 s.
    access_cache_ttl_s: float = Field(default=30.0, ge=0, le=30)
    # FR-ACC-02: JSON seed of departments; unset uses the bundled finance seed.
    access_seed_file: str = ""
    # FR-CHK-03: cl100k_base tokens per chunk and overlap.
    chunk_tokens: int = Field(default=512, gt=0)
    chunk_overlap: int = Field(default=64, ge=0)
    chunk_min_section_tokens: int = Field(default=100, ge=0)  # FR-CHK-13
    # FR-CK2-06: LLM context blurb per chunk; off falls back to the heading path.
    chunk_context_enabled: bool = True
    chunk_context_max_tokens: int = Field(default=100, gt=0)
    chunk_context_doc_tokens: int = Field(default=6000, gt=0)
    # Context model (Ollama only, D-0147): its own model, context window and parallel calls, so
    # the whole document fits and Ollama reuses its cached prefix across a document's chunks.
    chunk_context_model: str | None = None  # unset = llm_fast_model, then llm_model
    chunk_context_num_ctx: int | None = Field(default=None, gt=0)  # unset = Ollama's default
    chunk_context_concurrency: int = Field(default=1, gt=0)  # match OLLAMA_NUM_PARALLEL
    chunk_context_timeout_s: float | None = Field(default=None, gt=0)  # unset = llm_timeout_s
    # FR-CK2-09: off until the eval A/B picks the method; 0.35 is a starting value.
    chunk_semantic_enabled: bool = False
    chunk_semantic_threshold: float = Field(default=0.35, ge=-1, le=1)
    # FR-TSQ-13: search small child chunks, answer from the larger parent they came from.
    chunk_parent_child_enabled: bool = False
    chunk_parent_tokens: int = Field(default=1024, gt=0)
    chunk_child_tokens: int = Field(default=128, gt=0)
    index_max_retries: int = Field(default=3, ge=0)
    # D-0175, D-0183: jobs the worker runs at once per queue. Each parse job needs Docling memory.
    worker_parse_jobs: int = Field(default=1, gt=0)
    worker_index_jobs: int = Field(default=1, gt=0)
    worker_graph_jobs: int = Field(default=1, gt=0)
    # Table questions (spec 018, ADR-0010).
    table_query_enabled: bool = True
    table_candidates: int = Field(default=5, gt=0, le=20)
    table_max_rows: int = Field(default=50, gt=0)
    table_max_stored_rows: int = Field(default=20_000, gt=0)
    table_query_timeout_ms: int = Field(default=3000, gt=0)
    # Graph questions (spec 019, ADR-0011); extraction is switched on per department.
    graph_extract_model: str | None = None  # Ollama only; unset = llm_model
    graph_extract_timeout_s: float = Field(default=120, gt=0)
    graph_batch_chunks: int = Field(default=20, gt=0)
    graph_max_chunks: int = Field(default=400, gt=0)
    graph_max_hops: int = Field(default=2, ge=1, le=2)
    graph_max_evidence: int = Field(default=4, gt=0)
    graph_max_relations: int = Field(default=60, gt=0)
    graph_query_timeout_s: float = Field(default=5, gt=0)
    # Spec 017 evaluation: judge on local Ollama only (BR-EVL-04).
    eval_judge_model: str = "qwen2.5:7b-instruct"
    eval_judge_timeout_s: float = Field(default=120.0, gt=0)
    eval_run_concurrency: int = Field(default=1, gt=0)  # NFR-EVL-02
    eval_gate_max_drop: float = Field(default=0.05, ge=0, le=1)  # FR-EVL-12
    # NFR-EVL-03: judge metrics gate only after the agreement check passes (D-0158).
    eval_judge_trusted: bool = False
    eval_online_sample_rate: float = Field(default=0.1, ge=0, le=1)  # FR-EVL-14
    eval_online_sweep_minutes: int = Field(default=15, gt=0)
    eval_synth_model: str | None = None  # unset = eval_judge_model (FR-EVL-16)
    index_sweep_minutes: int = Field(default=5, gt=0)
    # Days after the last message before a conversation is deleted (FR-OPS-01); 0 = never.
    conversation_retention_days: int = Field(default=90, ge=0)

    # Retrieval core (spec 005, plan "Settings", D-0079, D-0080). Cohere is called over httpx
    # (D-0081); without COHERE_API_KEY searches skip rerank and report it (FR-RET-08).
    cohere_api_key: SecretStr | None = None
    rerank_provider: Literal["cohere"] = "cohere"
    rerank_model: str = Field(default="rerank-v3.5", min_length=1)
    # D-0084: 0.6 s keeps search p95 under 1 s (NFR-RET-01); slower calls degrade rerank.
    rerank_timeout_s: float = Field(default=2.0, gt=0)  # D-0152: measured Cohere p95 1.49 s
    # FR-CK2-02: longest Retry-After wait for one retry on 429; longer waits degrade at once.
    rerank_retry_budget_s: float = Field(default=0.3, ge=0)
    # Guardrails (spec 012, D-0113, D-0116). D-0117: injection threshold 0.2 plus persona/goal
    # rules blocks 20/20 of the AC-GRD-02 sample with 0/20 benign questions flagged.
    # FR-CK2-04: comma-separated firm, product and brand terms never redacted as PII.
    pii_allow_terms: str = ""
    guardrail_injection_threshold: float = Field(default=0.2, gt=0, lt=1)
    guardrail_toxicity_threshold: float = Field(default=0.5, gt=0, lt=1)
    # FR-GRD-04, D-0120: NeMo topic denylist, embeddings-only similarity threshold.
    guardrail_topic_enabled: bool = True
    guardrail_topic_threshold: float = Field(default=0.6, gt=0, lt=1)
    # FR-GRD-11, D-0123: NeMo LLM self-check input flow (one LLM call per turn); off by default.
    guardrail_nemo_self_check: bool = False
    # Per-rail call timeout; a timeout counts as a rail failure (BR-GRD-01).
    guardrail_timeout_s: float = Field(default=2.0, gt=0)
    # FR-GRD-13, D-0121: input blocks per user that start a chat cooldown.
    guardrail_cooldown_blocks: int = Field(default=3, gt=0)
    guardrail_cooldown_window_s: int = Field(default=600, gt=0)
    guardrail_cooldown_s: int = Field(default=600, gt=0)
    # FR-GRD-12: ingestion classifier threshold (documents, separate from chat's 0.2).
    guardrail_document_injection_threshold: float = Field(default=0.5, gt=0, lt=1)
    # Spec 015 (D-0142): contextual injection risk for ingested documents.
    guardrail_risk_low: float = Field(default=0.15, gt=0, lt=1)
    guardrail_risk_high: float = Field(default=0.9, gt=0, lt=1)
    guardrail_risk_context_tokens: int = Field(default=512, gt=0)
    guardrail_risk_max_judged: int = Field(default=5, ge=0)
    guardrail_risk_judge_timeout_s: float = Field(default=30.0, gt=0)
    retrieval_prefetch: int = Field(default=50, gt=0)
    retrieval_candidates: int = Field(default=20, gt=0)
    retrieval_final_k: int = Field(default=8, gt=0)
    retrieval_mmr_lambda: float = Field(default=0.7, ge=0, le=1)
    retrieval_max_query_chars: int = Field(default=2000, gt=0)

    # Picture description (spec 006, D-0087): Qwen2.5-VL on Ollama's OpenAI-compatible API.
    vision_enabled: bool = True
    vision_base_url: str = Field(default="http://localhost:11434/v1", min_length=1)
    vision_model: str = Field(default="qwen2.5vl:7b", min_length=1)
    vision_timeout_s: float = Field(default=120, gt=0)
    vision_max_pictures: int = Field(default=30, ge=0)
    # FR-FIG-20/21 (D-0095): answer length cap and pictures described at once (match
    # OLLAMA_NUM_PARALLEL; on an M1 more than 2 mostly shares the GPU).
    vision_max_tokens: int = Field(default=512, gt=0)
    vision_concurrency: int = Field(default=2, ge=1, le=8)
    # FR-FIG-23: larger pictures are shrunk to this many pixels; at about 784 pixels per token,
    # 1.2 million leave room for the prompt and the answer in Ollama's default 4096 tokens.
    vision_max_pixels: int = Field(default=1_200_000, ge=100_000)
    # FR-FIG-02: pictures below this share of the page area (logos, icons) are skipped.
    vision_min_area: float = Field(default=0.05, ge=0, le=1)
    vision_min_width: float = Field(default=0.4, ge=0, le=1)  # FR-FIG-11
    vision_context_words: int = Field(default=80, ge=0)  # FR-FIG-10

    # Chat LLM (spec 008, D-0100/D-0102/D-0108): `local` uses Ollama's native /api/chat at
    # llm_base_url; `openai` uses OPENAI_API_KEY and llm_openai_model; `anthropic` uses
    # ANTHROPIC_API_KEY and llm_anthropic_model (D-0168).
    llm_provider: Literal["local", "openai", "anthropic"] = "local"
    llm_base_url: str = Field(default="http://localhost:11434", min_length=1)
    llm_model: str = Field(default="qwen2.5:7b-instruct", min_length=1)
    llm_openai_model: str = Field(default="gpt-4o-mini", min_length=1)
    # Fast model for the agent's control calls (route, plan, enhance, judge), same provider;
    # unset = the main model (latency, D-0109).
    llm_fast_model: str | None = None
    llm_openai_fast_model: str | None = None
    llm_anthropic_model: str = Field(default="claude-opus-5-6", min_length=1)
    llm_anthropic_fast_model: str | None = None
    # Unset = not sent (models without effort support, e.g. Haiku 4.5).
    llm_anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = "low"
    anthropic_base_url: str = Field(default="https://api.anthropic.com", min_length=1)
    llm_timeout_s: float = Field(default=60, gt=0)
    llm_max_tokens: int = Field(default=1024, gt=0)
    # Conversation memory (FR-AGT-09): last N turns verbatim + rolling summary of older ones,
    # refreshed once the unsummarised older history passes this many tokens (chars / 4).
    memory_recent_turns: int = Field(default=6, gt=0)
    memory_summary_tokens: int = Field(default=2000, gt=0)
    # Agent L2 (spec 009, D-0104).
    agent_l2_enabled: bool = True
    agent_max_subquestions: int = Field(default=3, ge=1, le=5)
    agent_max_retries: int = Field(default=1, ge=0, le=1)  # BR-AGL-01, D-0108
    agent_expansions: int = Field(default=2, ge=0, le=4)
    agent_hyde: bool = True
    # D-0111: evidence check by rerank score per sub-question (no LLM call); starting value.
    agent_judge_min_score: float = Field(default=0.3, ge=0, le=1)
    # D-0190: this many passages (or all, when fewer are found) go to the answer LLM whatever
    # their score; past it, D-0167 drops those with a lower rerank score. 0 = off, both.
    agent_min_chunks: int = Field(default=5, ge=0)
    agent_min_chunk_score: float = Field(default=0.4, ge=0, le=1)

    @property
    def gdrive_enabled(self) -> bool:
        return None not in (
            self.gdrive_client_id,
            self.gdrive_client_secret,
            self.gdrive_redirect_uri,
        )

    @field_validator(
        "langfuse_public_key",
        "langfuse_secret_key",
        "otel_exporter_otlp_endpoint",
        "admin_email",
        "admin_password",
        "gdrive_client_id",
        "gdrive_client_secret",
        "gdrive_redirect_uri",
        "gdrive_token_key",
        "pii_data_keys",
        "openai_api_key",
        "anthropic_api_key",
        "llm_anthropic_fast_model",
        "llm_anthropic_effort",
        "cohere_api_key",
        "graph_extract_model",
        "chunk_context_num_ctx",
        "chunk_context_timeout_s",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_min_bytes(cls, value: SecretStr) -> SecretStr:
        # NFR-AUTH-02: HS256 key of at least 256 bits.
        if len(value.get_secret_value().encode()) < 32:
            raise ValueError("must be at least 32 bytes")
        return value

    @model_validator(mode="after")
    def _admin_pair_complete(self) -> Self:
        if (self.admin_email is None) != (self.admin_password is None):
            raise ValueError("ADMIN_EMAIL and ADMIN_PASSWORD must be set together")
        return self

    @model_validator(mode="after")
    def _no_content_tracing_in_prod(self) -> Self:
        # FR-TRC-01 (D-0094): content tracing sends raw document text to Langfuse.
        if self.langfuse_trace_content and self.app_env == "prod":
            raise ValueError("LANGFUSE_TRACE_CONTENT must be false when APP_ENV=prod")
        return self

    @model_validator(mode="after")
    def _openai_llm_has_key(self) -> Self:
        if self.llm_provider == "openai" and self.openai_api_key is None:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        if self.llm_provider == "anthropic" and self.anthropic_api_key is None:
            raise ValueError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        return self

    @model_validator(mode="after")
    def _overlap_below_chunk(self) -> Self:
        if self.chunk_overlap >= self.chunk_tokens:
            raise ValueError("CHUNK_OVERLAP must be smaller than CHUNK_TOKENS")
        if self.chunk_parent_child_enabled and not (
            self.chunk_child_tokens < self.chunk_parent_tokens
            and self.chunk_overlap < self.chunk_parent_tokens
        ):
            raise ValueError(
                "CHUNK_CHILD_TOKENS and CHUNK_OVERLAP must be smaller than CHUNK_PARENT_TOKENS"
            )
        return self

    @model_validator(mode="after")
    def _retrieval_funnel_narrows(self) -> Self:
        # FR-RET-03/05: prefetch -> candidates -> final hits only ever narrows.
        if not self.retrieval_final_k <= self.retrieval_candidates <= self.retrieval_prefetch:
            raise ValueError("need RETRIEVAL_FINAL_K <= RETRIEVAL_CANDIDATES <= RETRIEVAL_PREFETCH")
        return self

    @model_validator(mode="after")
    def _gdrive_complete(self) -> Self:
        parts = (self.gdrive_client_id, self.gdrive_client_secret, self.gdrive_redirect_uri)
        if any(p is not None for p in parts) and not self.gdrive_enabled:
            raise ValueError(
                "GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET and GDRIVE_REDIRECT_URI "
                "must be set together"
            )
        if self.gdrive_enabled:
            if self.gdrive_token_key is None:
                raise ValueError("GDRIVE_TOKEN_KEY is required when the Drive connector is set")
            try:
                Fernet(self.gdrive_token_key.get_secret_value().encode())
            except ValueError:
                raise ValueError("GDRIVE_TOKEN_KEY must be a Fernet key") from None
        return self

    @model_validator(mode="after")
    def _pii_keys_usable(self) -> Self:
        keys = self.pii_data_keys
        try:
            cipher = FileCipher.parse(keys.get_secret_value() if keys else None)
        except ValueError:
            raise ValueError("PII_DATA_KEYS must hold base64 keys of 32 bytes") from None
        if self.pii_review_enabled and not cipher.enabled:
            raise ValueError("PII_DATA_KEYS is required when PII_REVIEW_ENABLED=true")
        return self

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


REQUIRED_ENV = frozenset(
    name.upper() for name, field in Settings.model_fields.items() if field.is_required()
)


def load_settings() -> Settings:
    """Raise ConfigError naming every missing or invalid key (FR-FND-03)."""
    try:
        return Settings()  # type: ignore[call-arg]  # L-0003
    except ValidationError as exc:
        # Model-level rules (no field loc) report their message instead of a key name.
        problems = sorted(
            f"{str(err['loc'][0]).upper()} ({err['type']})" if err["loc"] else err["msg"]
            for err in exc.errors()
        )
        raise ConfigError("Invalid configuration: " + ", ".join(problems)) from None
