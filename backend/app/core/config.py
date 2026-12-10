from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Dev/prod environment separation (docs/roadmap.md Sprint 1/10 DevOps goals).
    # Nothing in this codebase branched on this before -- it exists so
    # validate_production_config() below can fail the app fast at boot,
    # rather than each individual blank-key check only surfacing the first
    # time a real request happens to exercise that code path.
    environment: Literal["development", "production"] = "development"
    database_url: str = "postgresql+asyncpg://ai_recom:ai_recom@localhost:5432/ai_recom"
    redis_url: str = "redis://localhost:6379/0"
    # Real CRM course-export API (app.shabujglobal.com), confirmed live
    # 2026-09-26. Sanctum bearer-token auth: POST {base}/login with
    # email+password returns a token with NO expiry -- login.py caches it in
    # Redis indefinitely and only re-logs-in on a real 401, rather than
    # re-authenticating every sync. Credentials are real, so they live ONLY
    # in .env (gitignored), never in code, never logged.
    crm_api_base_url: str = "https://app.shabujglobal.com/api"
    crm_api_email: str = ""
    crm_api_password: str = ""
    # CRM-exported alumni documents are password-protected with one fixed,
    # CRM-wide convention (2026-10) -- never a per-upload secret an admin
    # types in, so this is applied automatically as the fallback whenever
    # an upload doesn't supply its own `password` (app/services/
    # alumni_intake.py's bulk_upload/bulk_upload_zip/add_documents). Blank
    # by default -- a blank fallback is simply never tried, same as no
    # password being given at all.
    alumni_default_document_password: str = ""
    pinecone_api_key: str = ""
    # Build the search's Pinecone handles and topic embeddings at server start so no
    # student pays for them. Tests turn this off (tests/conftest.py).
    # One Gemini per-minute budget for the API and Celery processes together, in Redis.
    gemini_shared_rate_limit: bool = True
    matching_warmup_enabled: bool = True
    # POST /matching/search is cut off after this many seconds and returns a 504, so a
    # stuck Gemini/Pinecone call fails fast instead of hanging. Measured searches take
    # 10-22 s.
    matching_search_timeout_seconds: float = 60.0
    pinecone_university_index: str = "university"
    pinecone_alumni_index: str = "alumni"
    # 3rd matching tier (docs/roadmap.md §9.15, picked up once real approved
    # rows exist): a real, separate index rather than a namespace within
    # the alumni index -- same real-checked cosine/1024-dim shape as the
    # other two, metadata stays id-only (this table's own id, never
    # GPA/IELTS/budget fields) matching the alumni index's own discipline.
    pinecone_approved_corpus_index: str = "approved-recommendations"
    firecrawl_api_key: str = ""
    firecrawl_base_url: str = "https://api.firecrawl.dev"
    llm_provider: str = "gemini"
    gemini_api_key: str = (
        ""  # first/primary key -- kept for backward compat with a single-key setup
    )
    # Additional real free-tier keys (2026-09-27, real request: scraping had
    # slowed down under the shared 12-calls/minute-per-key budget, see
    # llm_rate_limiter.py's own comment on why that budget exists at all).
    # Comma-separated; each gets its OWN independent per-minute budget in
    # get_structured_llm (app/services/llm.py's RotatingStructuredLLM), so N
    # keys give a real ~N x combined throughput increase, not just failover.
    # Blank means "just the one key above" -- the existing, unchanged
    # single-key behavior.
    gemini_api_keys_additional: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    # Course refresh runs read hundreds of pages one after another, so they use their own
    # model, one call at a time with a 6-10 s gap, and a long wait (30-60 s) after a 429.
    course_refresh_model: str = "gemini-3.5-flash-lite"
    course_refresh_gap_min_seconds: float = 6.0
    course_refresh_gap_max_seconds: float = 10.0
    pinecone_embed_model: str = "multilingual-e5-large"
    # 2026-10: query/document embedding moved off Pinecone's hosted
    # multilingual-e5-large inference (org-wide monthly token quota,
    # exhausted -- see roadmap §9.51) onto this Gemini model instead, called
    # directly via app/services/gemini_embed.py using the SAME
    # gemini_api_key_list rotation as every other Gemini call. Pinned to
    # output_dimensionality=1024 (gemini_embed.py) to match the EXISTING
    # Pinecone index dimension exactly, real-confirmed live -- every
    # already-stored vector stays at the same index/id, only the embedding
    # SOURCE changes. pinecone_embed_model/PINECONE_EMBED_MODEL above is
    # kept only as the historical record of what every vector currently
    # in Pinecone was originally embedded with before this migration.
    gemini_embed_model: str = "gemini-embedding-001"
    # Sprint 7 matching engine (docs/roadmap.md). Both indexes confirmed
    # metric=cosine, dimension=1024 (real-checked against the live Pinecone
    # project) -- score >= threshold is the correct comparison direction for
    # both, but the two numbers below come from very different evidence and
    # are NOT interchangeable:
    #
    # alumni_match_threshold: first set (0.78) against the 3 real stored
    # alumni stories, scored with Pinecone's hosted e5 model (relevant
    # queries 0.839/0.864, irrelevant 0.786/0.736). Embedding moved to Gemini
    # (gemini-embedding-001) in 2026-10, which scores the same pairs lower, so
    # 0.78 became a knife edge: re-measured 2026-10-20 on the 7 usable alumni
    # in the dev database, each scored against a query built from its OWN
    # fields, the same person's story scored 0.770 to 0.801 (2 of 7 under
    # 0.78, so an identical profile could be missed) while stories of other
    # people averaged 0.666 (worst case 0.802, always a near-identical
    # major). A field changing wording ("BBA" vs "Bachelor of Business
    # Administration", a missing course or nationality) moved a same-person
    # score by up to 0.03. 0.75 keeps every same-person score in the sample
    # above the bar and stays above the average unrelated pair; it is STILL a
    # small-sample estimate (7 rows) -- re-measure as real alumni volume grows.
    # The CGPA/English closeness check (matching_closeness.py) remains the
    # second gate on how confidently a candidate is described.
    alumni_match_threshold: float = 0.75
    # university_match_threshold: raw scraped chunk text does NOT cleanly
    # separate relevant from irrelevant queries the way clean alumni-story
    # narrative text does on the same embedding model -- real-tested against
    # a real multi-university corpus (302 chunks across several real
    # universities), an irrelevant test query scored 0.833, HIGHER than a
    # relevant query's 0.823. No fixed threshold cleanly separates signal
    # from noise for this content type. 0.85 is a deliberate precision-
    # biased choice (favor an honest "no match" over a false positive,
    # matching this project's existing "never fake a result" instinct), not
    # a confidently-calibrated cutoff -- expect this to need retuning as
    # more real universities are scraped and it can be validated on a
    # larger, more representative sample. Deliberately a SEPARATE field from
    # alumni_match_threshold, not shared -- the two content types warrant
    # independent tuning.
    #
    # Re-measured 2026-10-20 under Gemini embeddings (3 student profiles against
    # 45 sampled chunks of each of 4 dev universities): the best chunk scored
    # only 0.61 to 0.68 for every pair, and a medical query did not rank the
    # medical school above the others (a business query scored it highest). So
    # the vector score carries no usable relevance signal for raw university
    # text and 0.85 is unreachable: every Tier 3 candidate is a "below
    # threshold" one, shown as "Other option to consider". That is deliberate
    # and honest -- do NOT lower this to make some of them "strong", it would
    # label matches with no real evidence behind them as confirmed.
    university_match_threshold: float = 0.85
    ocr_enabled: bool = True  # local Tesseract fallback for scanned/image-only PDFs
    tesseract_cmd: str = ""  # override path to tesseract.exe if it isn't on PATH
    pdf_storage_dir: str = "storage/pdfs"
    admin_cors_origins: str = "http://localhost:3000"  # comma-separated browser origins
    # Admin panel's own real, public base URL (2026-08-06, password reset) --
    # nothing needed this before: every prior email (OTP) is a code the
    # student types back into the SAME page they're already on, never a
    # link to a different origin. A reset email is the first thing that
    # needs to build an absolute URL pointing back at this app from outside
    # it. Dev default matches admin_cors_origins' own dev default.
    admin_panel_base_url: str = "http://localhost:3000"
    crm_shared_secret: str = (
        ""  # static server-to-server secret gating /crm, /submissions/*/verify,
    )
    # and /admin/submissions* -- must NEVER be sent to a browser; see app/core/auth.py
    # Email dispatch (originally Sprint 8/9.x's email-OTP unlock, now also
    # the full-report-link and password-reset emails): Resend's plain
    # HTTPS API, called directly via the httpx dependency already in this
    # project -- not a provider SDK package, which would be a second HTTP
    # client for a single POST this codebase already has the tooling for.
    # Empty api key means "Resend not configured" (dev/test default):
    # app/services/email.py degrades to logging the code/link server-side
    # instead of raising, the same "don't take down the real feature over
    # an optional integration" posture search_cache.py already uses for a
    # down Redis.
    #
    # resend_from_email is deliberately Resend's own shared test-mode sender
    # (onboarding@resend.dev), NOT a real @shabujglobal.com address (2026-08-01
    # decision): domain verification for shabujglobal.com is blocked on real
    # DNS access, which isn't available yet. Test mode can only deliver to the
    # Resend account's OWN signup email, not real students -- this is a
    # temporary send-path proof, not production-ready delivery. Once DNS
    # access exists and the domain is verified in Resend, switching to a real
    # sender is a config-only change (this field's value), no code change.
    resend_api_key: str = ""
    resend_from_email: str = "onboarding@resend.dev"

    # EmailJS (2026-08-06) -- the real, working send path while
    # shabujglobal.com stays domain-unverified in Resend (see above): EmailJS
    # sends AS a real connected Gmail/Outlook account (set up once in the
    # EmailJS dashboard, not here), so it needs no domain verification at all
    # and can actually deliver to real student inboxes today. app/services/
    # email.py prefers this provider whenever every one of these four is set;
    # blank (any one of them) falls through to Resend, then to the existing
    # log-the-code dev fallback if that's blank too -- same "an optional
    # integration being unconfigured must never take down the real feature"
    # posture as everything else in this file.
    #
    # emailjs_public_key is EmailJS's own "user_id" REST param; emailjs_
    # private_key is the ACCOUNT'S private key, required as the "accessToken"
    # param for any non-browser (server-side) call -- EmailJS blocks API
    # calls from outside a browser origin by default, until "Allow EmailJS
    # API for non-browser applications" is switched on in Account > Security
    # AND the request includes this token. Never send the private key to a
    # browser (same posture as crm_shared_secret above) -- it grants full
    # send-as-this-account permission, unlike the public key.
    emailjs_service_id: str = ""
    emailjs_template_id: str = ""
    emailjs_public_key: str = ""
    emailjs_private_key: str = ""

    # Backend's own real, public base URL (2026-10, full-report email
    # link) -- same reasoning as admin_panel_base_url above: nothing
    # before this needed the BACKEND's own public origin (every prior
    # thing a browser/email referenced was either the admin panel's own
    # origin or a code typed back into the same page). The report-ready
    # email needs to build an absolute GET /widget/reports/{token} URL
    # pointing at this app from outside it.
    backend_base_url: str = "http://localhost:8000"

    # Cloudflare R2 upload (app/services/file_storage.py's R2FileStorage,
    # the minio dependency it needed, and the account_id/access_key/secret/
    # bucket_name fields that used to live here) was removed 2026-10-24 --
    # CRM (below) had already been the sole live upload backend since
    # 2026-10-01, R2 was only an unexercised "one-field revert" safety net,
    # and cutting it trims one more package out of an already slow/fragile
    # backend Docker build (docs/roadmap.md 9.62/9.63).
    #
    # r2_public_base_url is KEPT, deliberately -- it's the bucket's old
    # "Public Development URL" (pub-<hex>.r2.dev), needed only by
    # file_storage.resolve_r2_url to resolve a PRE-2026-10-01 `r2://<key>`
    # storage_path (real rows written before the CRM switch) back into a
    # real, fetchable download URL. No new upload ever reads this field;
    # leaving it blank only breaks downloading files that predate the
    # switch, it does not disable or re-enable any upload path.
    r2_public_base_url: str = ""

    # r2_account_id/r2_access_key_id/r2_secret_access_key/r2_bucket_name
    # are ALSO kept, but unlike r2_public_base_url above, no code reads
    # them any more -- nothing in this codebase uses them. They stay
    # declared here purely as historical accommodation; model_config now
    # sets extra="ignore" (2026-10), so unrecognized env vars in a real
    # .env.prod (BOOTSTRAP_ADMIN_*, POSTGRES_*, NEXT_PUBLIC_*, etc.) no
    # longer crash Settings() at import time. Removing these four fields
    # (and their values from .env.prod on the VPS) is safe to do later,
    # at leisure, with no code change needed either way; leaving the
    # values set costs nothing (blank string, same as every unused setting
    # default here).
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""

    # file_storage_provider (2026-10-01): which backend app.services.
    # file_storage.get_file_storage returns. "crm" (the real CRM's own
    # POST {crm_api_base_url}/upload, reusing crm_api_email/password auth)
    # is the only valid value for a new upload -- "r2" was removed
    # 2026-10-24 and now makes get_file_storage raise
    # FileStorageNotConfiguredError rather than return anything.
    file_storage_provider: str = "crm"

    @property
    def gemini_api_key_list(self) -> list[str]:
        """gemini_api_key (if set) followed by every key in
        gemini_api_keys_additional, in that order -- the order becomes the
        rotation order in get_structured_llm, deliberately deterministic
        (not shuffled) so which key is "first" is predictable/debuggable."""
        keys = [self.gemini_api_key] if self.gemini_api_key else []
        keys += [k.strip() for k in self.gemini_api_keys_additional.split(",") if k.strip()]
        return keys


@lru_cache
def get_settings() -> Settings:
    return Settings()


class ProductionConfigError(RuntimeError):
    """Raised at app startup -- see validate_production_config below."""


def validate_production_config(settings: Settings) -> None:
    """Refuse to boot in production with a blank critical secret.

    Each of these already fails loudly the first time a real request
    exercises that code path (require_shared_secret's 503, get_structured_llm's
    LLMNotConfiguredError, clients.pinecone being None) -- this doesn't change
    that. It exists because "fails correctly on first real use" can mean a
    misconfiguration goes unnoticed for hours after a production deploy;
    failing at boot surfaces it immediately instead. Not run in development,
    where resend_api_key blank (log the OTP instead of emailing it) and the
    other blank-key fallbacks are the intended, documented default.
    """
    missing: list[str] = []
    if not settings.crm_shared_secret:
        missing.append("CRM_SHARED_SECRET")
    if not settings.pinecone_api_key:
        missing.append("PINECONE_API_KEY")
    # Either real provider is acceptable -- EmailJS is the one that can
    # actually deliver to real students today (see this file's own comment
    # above), Resend is kept for when shabujglobal.com is domain-verified.
    emailjs_configured = bool(
        settings.emailjs_service_id
        and settings.emailjs_template_id
        and settings.emailjs_public_key
        and settings.emailjs_private_key
    )
    if not settings.resend_api_key and not emailjs_configured:
        missing.append(
            "RESEND_API_KEY or EMAILJS_SERVICE_ID/EMAILJS_TEMPLATE_ID/"
            "EMAILJS_PUBLIC_KEY/EMAILJS_PRIVATE_KEY"
        )
    if settings.llm_provider == "gemini" and not settings.gemini_api_key:
        missing.append("GEMINI_API_KEY")
    if settings.file_storage_provider == "crm" and not (
        settings.crm_api_email and settings.crm_api_password
    ):
        missing.append("CRM_API_EMAIL/CRM_API_PASSWORD (file_storage_provider=crm)")
    if missing:
        raise ProductionConfigError(
            "Refusing to start in production with missing config: " + ", ".join(missing)
        )
