# ShabujGlobal AI University Recommendation System — সম্পূর্ণ সিস্টেম ডকুমেন্টেশন

> এই ডকুমেন্টটি একটি প্রেজেন্টেশনের জন্য তৈরি — CEO, ম্যানেজমেন্ট, সিনিয়র ডেভেলপার, সিকিউরিটি ও QA — সবার প্রশ্নের উত্তর একসাথে দেওয়ার উদ্দেশ্যে। প্রতিটি সংখ্যা, থ্রেশহোল্ড, এবং সিদ্ধান্ত সরাসরি বর্তমান কোড ও ডকুমেন্টেশন থেকে পড়ে নেওয়া (কোনো অনুমান নয়)। যেখানেই সম্ভব ফাইলের নাম উল্লেখ করা হয়েছে, যাতে যে কেউ চাইলে নিজে গিয়ে verify করতে পারে।

---

## ভূমিকা — সিস্টেমটা আসলে কী করে

এটা একটা AI-চালিত ইউনিভার্সিটি recommendation সিস্টেম। একজন ছাত্র/ছাত্রী ওয়েবসাইটে embed করা একটা chat widget-এ নিজের একাডেমিক প্রোফাইল দেয় (গ্রেড, IELTS/PTE/TOEFL স্কোর, পছন্দের দেশ, বাজেট, ভিসা history ইত্যাদি) — আর সিস্টেম তাকে বাস্তব ডেটার ওপর ভিত্তি করে (আগের ছাত্রদের সত্যিকারের সাফল্যের গল্প + ইউনিভার্সিটির নিজস্ব ওয়েবসাইট/PDF থেকে scrape করা তথ্য) কয়েকটা ইউনিভার্সিটি সাজেস্ট করে, প্রতিটার সাথে একটা মানুষের-মতো ব্যাখ্যা সহ।

চারটা বাস্তব কম্পোনেন্ট আছে (`docs/architecture.md`):
1. **Backend** — FastAPI (Python), সব business logic এখানে
2. **Admin Panel** — Next.js, স্টাফরা এখান থেকে ইউনিভার্সিটি/alumni ডেটা ম্যানেজ করে, লিড দেখে
3. **Student Widget** — Preact + Vite, ছাত্ররা যেটার সাথে সরাসরি কথা বলে
4. **Celery Worker** — ভারী কাজ (scrape, ইমেইল) ব্যাকগ্রাউন্ডে চালায়, ব্যাকএন্ডের সাথে একই Docker image ব্যবহার করে, শুধু আলাদা command

---

## ১. টেক স্ট্যাক (প্রকৃত dependency লিস্ট থেকে)

### Backend — `backend/pyproject.toml`
| জিনিস | লাইব্রেরি |
|---|---|
| Web framework | FastAPI (>=0.115), Uvicorn |
| ডেটাবেস | PostgreSQL, SQLAlchemy (async, >=2.0), asyncpg, Alembic (migration) |
| Cache/Queue | Redis (>=5.0), Celery[redis] (>=5.4) |
| Vector DB | Pinecone (>=5.0) — client লাইব্রেরি |
| Log storage | MongoDB (pymongo >=4.9) — বর্তমানে ব্যবহৃত হচ্ছে না (§৭ দেখুন) |
| ডেটা validation | Pydantic (>=2.7, email extras সহ), pydantic-settings |
| HTTP client | httpx |
| AI/LLM | google-genai (>=1.0) — Gemini মডেল কল করার জন্য |
| PDF/DOCX পড়া | pypdf, python-docx, pypdfium2 |
| OCR | pytesseract + Pillow (scan করা PDF-এর জন্য, Tesseract লোকাল ইঞ্জিন) |
| দেশের নাম | pycountry |
| Fuzzy matching | rapidfuzz (>=3.9) |
| পাসওয়ার্ড হ্যাশ | argon2-cffi |
| ফাইল স্টোরেজ (R2) | minio (>=7.2) — S3-compatible SDK, boto3 নয় |
| Multipart upload | python-multipart |

**Dev-only (production-এ থাকে না):** pytest, black, ruff, pymupdf (শুধু টেস্ট ফিক্সচার বানাতে ব্যবহৃত হয়, প্রকৃত অ্যাপ কোডে কখনো import হয় না)।

Python ভার্সন: `>=3.12`। কোড কনভেনশন: black + ruff (line-length 100), সব ফাংশনে type hint বাধ্যতামূলক।

### Admin Frontend — `frontend/admin/package.json`
Next.js ^15.3, React ^19, TypeScript (strict mode), Tailwind CSS v4 (`@tailwindcss/postcss`), Zod (form validation), sonner (toast notification), i18n-iso-countries (দেশের নাম/কোড)।

### Student Widget — `frontend/widget/package.json`
Preact ^10.24 (React-এর হালকা বিকল্প — widget-এর সাইজ ছোট রাখার জন্য ইচ্ছাকৃত পছন্দ), Vite ^6 (build tool), TypeScript, Tailwind v4, valibot (form validation — Zod-এর বদলে, widget হালকা রাখতে), libphonenumber-js (dev dependency, ফোন নম্বর validation), vite-plugin-css-injected-by-js (CSS-কে JS-এর ভেতরে inject করে, যাতে host page-এ আলাদা `<link>` ট্যাগ বসাতে না হয়)।

> **লক্ষণীয়:** Admin panel-এ Zod, Widget-এ valibot — দুটো ভিন্ন ভ্যালিডেশন লাইব্রেরি, ইচ্ছাকৃতভাবে। Widget-টা ছাত্রদের ব্রাউজারে সরাসরি লোড হয় (কোনো host ওয়েবসাইটে embed হয়ে), তাই ওর bundle size সবচেয়ে গুরুত্বপূর্ণ — সেই কারণে valibot (Zod-এর চেয়ে ছোট) বেছে নেওয়া হয়েছে।

### AI (Gemini) — ঠিক কোথায়, কখন ব্যবহার হয় (সম্পূর্ণ তালিকা)

সিস্টেমে **একটাই** AI মডেল সংযুক্ত: Google-এর **`gemini-3.1-flash-lite`** (`google-genai` SDK দিয়ে, `GeminiStructuredLLM`-এর মাধ্যমে ডাকা হয়)। নিচে প্রতিটা real জায়গা যেখানে এটা call হয়, আর ঠিক কখন সেটা চলে:

| AI কী করে | মডেল | ঠিক কখন চলে | ফাইল |
|---|---|---|---|
| Scrape/PDF কনটেন্ট থেকে ইউনিভার্সিটির ফিল্ড (fee, IELTS/CGPA requirement) বের করা | gemini-3.1-flash-lite | শুধু staff যখন কোনো ইউনিভার্সিটির "delta-check" (update-check) চালায় | `metadata_delta.py` |
| একটা chunk পড়ে সেটা কোন specific program/course নিয়ে সেটা tag করা | gemini-3.1-flash-lite | প্রতিটা নতুন chunk তৈরির সময়, স্বয়ংক্রিয়ভাবে (scrape বা PDF cutover-এর অংশ) | `chunk_tagging.py` |
| একটা আপলোড করা document (certificate, transcript ইত্যাদি) পড়ে গ্রেড/মেজর/স্কোর বের করা | gemini-3.1-flash-lite | প্রতিটা আপলোড করা ফাইলের জন্য একবার — alumni bulk-upload এবং widget document-upload দুটোতেই | `alumni_extraction.py` |
| একাধিক document-এর তথ্য মিলিয়ে একটাই ফাইনাল প্রোফাইল বানানো | gemini-3.1-flash-lite | প্রতি batch/submission-এ একবার, সব ফাইল extract হওয়ার পরপরই | `alumni_merge.py` |
| Regex-এ ধরা না-পড়া নাম খুঁজে বের করা (redaction-এর জন্য) | gemini-3.1-flash-lite | প্রতিটা আপলোড করা ফাইলের জন্য, extraction-এর ঠিক আগে | `pii_llm.py` |
| Alumni-র anonymized success story লেখা | gemini-3.1-flash-lite | শুধু staff যখন একটা alumni profile চূড়ান্তভাবে "store" করে | `alumni_story.py` |
| প্রতিটা suggested university কেন ফিট করে (বা করে না) তার real ব্যাখ্যা লেখা | gemini-3.1-flash-lite | প্রতিটা student search-এই | `matching_ranking.py` |
| Strong match না পেলে honest উপদেশ লেখা | gemini-3.1-flash-lite | শুধু যখন কোনো match পাওয়া যায় না, বা মাত্র ১টা দুর্বল result পাওয়া যায় | `matching_advisor.py` |

**একটা সম্পূর্ণ ভিন্ন ধরনের AI ব্যবহার — টেক্সটকে সংখ্যায় রূপান্তর:** Gemini থেকে আলাদা, সিস্টেম টেক্সটকে তুলনার জন্য সংখ্যার তালিকায় (embedding) রূপান্তর করতে **`multilingual-e5-large`** মডেল ব্যবহার করে — এটা Gemini না, এটা সরাসরি Pinecone (search database) থেকে আসে। এটা চলে: student search করলে (প্রোফাইল সংখ্যায় রূপান্তর হয়), নতুন alumni story সেভ হলে, নতুন approved recommendation সেভ হলে, আর নতুন university content যোগ হলে।

**Email পাঠানোর জন্য:** AI না হলেও, এটা একটা গুরুত্বপূর্ণ real integration — OTP কোড আর admin password-reset ইমেইল পাঠানো হয় **EmailJS** দিয়ে প্রথমে (staff-এর নিজস্ব Gmail/Outlook account থেকে, কোনো domain verification ছাড়াই কাজ করে), fail করলে **Resend**-এ fallback হয় (`app/services/email_dispatch.py`)।

---

## ২. সম্পূর্ণ ফ্লো: Widget থেকে ফলাফল পর্যন্ত

### ২.১ Stage 1 — Widget-এর নিজস্ব classification (`backend/app/services/widget.py`)

ছাত্র প্রোফাইল সাবমিট করলে দুইটা ধাপ হয়, দুটোই সিঙ্ক্রোনাসভাবে, কোনো AI কল ছাড়াই (pure logic):

**ধাপ ১ — Minimum threshold check** (`widget_threshold.py`):
- নাম, previous major, desired course — এগুলো "gibberish" কিনা চেক হয়: যদি কোনো টেক্সটে ৪+ লাতিন অক্ষর থাকে আর একটাও vowel না থাকে বা একটাও consonant না থাকে, সেটাকে gibberish ধরা হয় (যেমন "asdfgh")। অ-লাতিন স্ক্রিপ্ট (বাংলা, আরবি ইত্যাদি) সম্পূর্ণ ছাড় পায় — এই চেক শুধু লাতিন হরফের জন্য।
- **CGPA বা grade_descriptor — যেকোনো একটা লাগবেই**, দুটোই আবশ্যক না (XOR লজিক): `if cgpa is None: if not grade_descriptor: problems.append(...)`। এটা সংখ্যাভিত্তিক CGPA-বিহীন গ্রেডিং সিস্টেমের (First Class, Distinction ইত্যাদি) ছাত্রদের জন্য রাখা হয়েছে।
- থ্রেশহোল্ড fail করলে `status="incomplete"` রিটার্ন হয়, কোনো matching চলে না।

**ধাপ ২ — 4-category matrix** (`widget_matrix.py`) — থ্রেশহোল্ড পাস করলেই চলে:

এই চারটা ক্যাটাগরি **সম্পূর্ণ স্বাধীনভাবে** মূল্যায়ন হয় এবং **একসাথে একাধিক ক্যাটাগরিতে পড়তে পারে** — একটাতে ম্যাচ করলেই থেমে যাওয়া হয় না (CLAUDE.md-এর নিয়ম, roadmap §9.6-এর বাগ থেকে শেখা):

| ক্যাটাগরি | কখন apply হয় | মানে কী |
|---|---|---|
| **A** | English test স্কোর + বাজেট + পছন্দের দেশ — তিনটাই দেওয়া আছে | প্রোফাইল সম্পূর্ণ, plain hard-filter চালানো যায় |
| **B** | English test স্কোর দেওয়া নেই | রেজোলিউশন অর্ডার: আগের শিক্ষা পুরোপুরি ইংরেজিতে হলে → `waived`; নাহলে MOI (Medium of Instruction) letter accepted হলে → `moi_accepted`; নাহলে → `conditional_admission_pathway` |
| **C** | বাজেট বা পছন্দের দেশ (বা দুটোই) নেই | budget না থাকলে ৩টা bracket-এ ভাগ করা হয়: `high`, `moderate`, `low_no_tuition` |
| **D** | ভিসা reject হওয়ার history আছে | সেই দেশগুলোকে negative filter হিসেবে ব্যবহার করা হয় |

উদাহরণ: একজন ছাত্রের English স্কোর নেই **এবং** আগে ভিসা reject হয়েছে — সে B+D দুটোতেই পড়বে, শুধু B-তে না।

### ২.২ ডেটা সোর্স — Staging → Cutover লাইফসাইকেল

ইউনিভার্সিটির তথ্য তিনটা উৎস থেকে আসে:
1. **Scrape** — whitelist করা URL থেকে Firecrawl API দিয়ে
2. **PDF upload** — heading অনুযায়ী স্বয়ংক্রিয়ভাবে section-এ ভাগ হয়
3. **Excel bootstrap import** — শুরুতে বাল্ক ডেটা ঢোকানোর জন্য

তিনটাই একই নিয়ম মেনে চলে (`docs/architecture.md`, `docs/schema.sql`):
- নতুন ডেটা প্রথমে **`staging`** স্ট্যাটাসে যায় (কখনো সরাসরি live হয় না)
- Admin manual review করে
- Review পাশ করলে **cutover** হয় — `staging` → `scraped` status পরিবর্তন, আর তখনই Pinecone-এ vector আপলোড (upsert) হয়
- মেটাডেটার ক্ষেত্রে (যেমন tuition fee) — প্রতিটা ফিল্ড আলাদা row হিসেবে `university_metadata_staging`-এ যায়; যদি লাইভ ভ্যালু না থাকে বা প্রস্তাবিত ভ্যালু লাইভ ভ্যালুর সাথে মিলে যায়, সেটা **স্বয়ংক্রিয়ভাবে** apply হয়ে যায় — শুধু যেসব ফিল্ডে সত্যিকারের ভিন্নতা আছে, সেগুলো manual review-এর জন্য আটকে থাকে।

**Status ভ্যালু** সবসময় এই তিনটার একটা: `staging` | `scraped` | `flagged` — নতুন ভ্যালু কখনো তৈরি করা হয় না (CLAUDE.md নিয়ম)।

**"Remove" মানে flag, hard delete না** — whitelist URL বা PDF link সরালে সেটা `status='removed'` হয়ে যায়, চাংক ডিলিট হয় না। শুধু **Purge** action আসল hard delete করে।

**Delete-এর ক্রম সবসময় নির্দিষ্ট: Pinecone আগে, তারপর Postgres** — কখনো উল্টো না (CLAUDE.md, roadmap §9.2)। কারণ: Postgres row আগে গেলে আর Pinecone কল fail করলে, সেই vector চিরতরে orphan হয়ে যায় — কোনো row-ই আর তাকে ট্র্যাক করে না।

**Restore (un-flag)** শুধু source-লেভেলে কাজ করে, chunk-কে সরাসরি ফিরিয়ে আনে না — restore করা content আবার live হতে হলে একটা নতুন scrape + cutover লাগবে। এটা ইচ্ছাকৃতভাবে roadmap-এর পুরনো প্ল্যান (§6, সরাসরি flagged→scraped ফ্লিপ করা) থেকে সরে আসা একটা final সিদ্ধান্ত (২০২৬-০৭-১৬), stale ডেটা protection-এর জন্য।

### ২.৩ Matching Engine — ৩-স্তর (৩-Tier) সিস্টেম

**ক্রম:** Alumni-precedent → Approved-corpus (৩য় স্তর) → University-fallback। পরের প্রতিটা স্তর আগের স্তরে match হওয়া ইউনিভার্সিটিগুলো বাদ দিয়ে খোঁজে (duplicate এড়াতে)।

#### ধাপ A — Hard Filter (`matching_filters.py`)
এটা প্রথমে চলে, vector search-এর আগে। দুই ধরনের শর্ত:

**Fixed (ছাত্র কখনো পরিবর্তন করতে পারবে না):**
- পছন্দের দেশ — শুধু দেওয়া থাকলে filter হয়
- ভিসা reject history — সেই দেশ বাদ
- বাজেট — `average_tuition_fee_annual_gbp IS NULL অথবা <= বাজেট`

**Academic (ছাত্র উন্নত করতে পারবে):**
- CGPA — শুধু `min_cgpa_required > 10` হলে compare হয় (কারণ ≤10 মানে স্কেল অস্পষ্ট, তাই filter-এ ব্যবহার করা হয় না — ভুল অনুমান করার চেয়ে filter না করা নিরাপদ)
- IELTS — শুধু ছাত্রের নিজের টেস্ট IELTS হলে compare হয় (PTE/TOEFL থেকে IELTS-এ কোনো conversion নেই — ইচ্ছাকৃত)

**সবচেয়ে গুরুত্বপূর্ণ নিয়ম:** ইউনিভার্সিটির কোনো ফিল্ড **NULL/unconfirmed মানে "filter করো না"**, কখনো zero threshold হিসেবে ধরা হয় না। কারণ NULL মানে "এই তথ্য কখনো scrape/PDF থেকে নিশ্চিত করা যায়নি" — ইউনিভার্সিটি নিজে সত্যিই requirement-হীন তা বোঝায় না।

#### ধাপ B — Vector Similarity Search (`matching_retrieval.py`, `config.py`)
- **Embedding model:** `multilingual-e5-large` (Pinecone-এর নিজস্ব inference API দিয়ে)
- **Metric:** Cosine similarity, ১০২৪-dimension
- **`ALUMNI_MATCH_THRESHOLD = 0.78`** — ৩ জন real alumni-র ওপর calibrate করা (দুটো relevant query 0.839/0.864 স্কোর করেছিল, দুটো irrelevant query 0.786/0.736)। ছোট sample-এর ওপর ভিত্তি করে, বড় sample-এ যাচাই করা হয়নি (স্বীকৃত সীমাবদ্ধতা)।
- **`UNIVERSITY_MATCH_THRESHOLD = 0.85`** — ৩০২টা real chunk-এর ওপর টেস্ট করা হয়েছিল, যেখানে একটা irrelevant query (0.833) একটা relevant query (0.823)-এর চেয়েও বেশি স্কোর করেছিল — মানে এই কনটেন্ট টাইপের জন্য কোনো fixed threshold পুরোপুরি signal-কে noise থেকে আলাদা করতে পারে না। 0.85 একটা **ইচ্ছাকৃত precision-biased সিদ্ধান্ত**, নিশ্চিত calibration না।
- **বাস্তব ফলাফল:** ২৪২টা real ইউনিভার্সিটির ডেটাসেটে, বাস্তবসম্মত প্রায় সব প্রোফাইলের জন্য **কোনো ইউনিভার্সিটিই 0.85 threshold পার করে না** (real স্কোর সাধারণত 0.81–0.84-এর মধ্যে থাকে)। মানে `meets_threshold=False` fallback ফলাফলই বেশিরভাগ ছাত্র দেখে, এটা exception না, বরং common case।
- **অতিরিক্ত closeness check** (শুধু alumni-based candidate-এর জন্য, ভেক্টর স্কোরের ওপরে extra layer): ছাত্রের CGPA alumni-র CGPA-র ১০ percentage point-এর মধ্যে থাকতে হবে (`ALUMNI_CGPA_CLOSENESS_MARGIN_PCT = 10.0`)। English score margin: IELTS ০.৫, PTE ৫.০, TOEFL ৬.০ — প্রতিটা টেস্টের নিজস্ব বাস্তব গ্রানুলারিটি অনুযায়ী আলাদাভাবে ঠিক করা, কোনো cross-conversion নেই। এই extra check লাগে কারণ ভেক্টর স্কোর মূলত major/degree/country টেক্সট থেকে হিসাব হয়, CGPA কখনো embedding-এর অংশ না।

#### ধাপ C — Re-ranking (Sprint 8 Part B, `matching_retrieval.py`, `rapidfuzz`)
- Pinecone থেকে প্রথমে **৩০টা** chunk তোলা হয় (`PER_CANDIDATE_RERANK_POOL_TOP_K`), যদিও শেষমেশ শুধু **১৫টা** ব্যবহার হয় (`PER_CANDIDATE_CHUNK_TOP_K`) — বাড়তি চাংক তোলা হয় যাতে সঠিক ম্যাচ পুরনো top-15 কাটঅফের ঠিক বাইরে থাকলেও ফিরে আসার সুযোগ পায়।
- `rapidfuzz`-এর `token_set_ratio` ব্যবহার করে ছাত্রের চাওয়া কোর্সের সাথে প্রতিটা chunk-এর `detected_program_tags` তুলনা করা হয়।
- এটা hard filter না — score যদি ৬০-এর নিচে হয় (`PROGRAM_TAG_MISMATCH_THRESHOLD = 60`), তাহলে সেই chunk-এর আসল Pinecone স্কোরকে **০.৫ দিয়ে গুণ** করা হয় (`PROGRAM_TAG_MISMATCH_PENALTY`) — soft down-weight, exclude না। যে chunk-এ কোনো ট্যাগই নেই (সাধারণ university-wide কনটেন্ট), তাকে কখনো penalty দেওয়া হয় না।
- এটা যোগ করা হয়েছিল একটা real বাগ ঠিক করতে: একটা Brunel MBA fee query-তে অপ্রাসঙ্গিক Engineering/Health-Sciences chunk পুরনো top-15-এর ভেতরে চলে এসেছিল re-rank ছাড়া।

#### ধাপ D — ৩-স্তরের ক্রম ও candidate slot ভরাট (`matching.py`, `matching_constants.py`)
- **Alumni-precedent:** টপ ৩ (`ALUMNI_TOP_K = 3`)
- **Approved-corpus (৩য় স্তর):** টপ ৩ (`APPROVED_RECOMMENDATION_TOP_K = 3`, ইচ্ছাকৃতভাবে alumni-র সমান)
- **University-fallback:** টপ ৫ (`UNIVERSITY_MAX_CANDIDATES = 5`), university index chunk-গ্রেইনড হওয়ায় প্রথমে ৩০টা raw query হয় (`UNIVERSITY_RAW_QUERY_TOP_K`), তারপর প্রতি ইউনিভার্সিটির সেরা chunk বেছে distinct ইউনিভার্সিটিতে ডিডুপ্লিকেট হয়।

**"সবসময় টার্গেট পর্যন্ত ভরাট করা" লজিক:** প্রথমে যেগুলো আসলেই threshold পার করে (`meets_threshold=True`) সেগুলো নেওয়া হয়; তারপর — যেহেতু বাস্তবে বেশিরভাগ query 0.85-এ কিছুই পার করে না — বাকি স্লট থ্রেশহোল্ড ছাড়াই পরবর্তী সর্বোচ্চ-স্কোরিং candidate দিয়ে ভরা হয় (`meets_threshold=False`)। তাই almost সবসময় result টার্গেট সংখ্যায় পৌঁছায় (alumni/approved-led path-এ ৩, pure fallback-এ ৫), even যদি কেউই সত্যিকারের বার পার না করে।

**"Confident" বনাম "other option"** ঠিক `meets_threshold`-এর সমান: `True` = সত্যিকারের নিশ্চিত ম্যাচ (vector threshold + alumni-র ক্ষেত্রে closeness check দুটোই পাশ); `False` = সৎ বিকল্প যেটা বার পার করেনি কিন্তু টার্গেট সংখ্যা পূরণ করতে দেখানো হচ্ছে। এই flag আগে থেকেই হিসাব করা — LLM কখনো নিজে এটা ঠিক করে না।

**No-match হলে:** `"No strong match was found among current alumni or university records for this profile."`

**Thin-result:** যদি মাত্র ১টা candidate থাকে (`THIN_RESULT_CANDIDATE_COUNT = 1`), তাহলেও near-miss advisor guidance যোগ হয়, যাতে সেটা অসম্পূর্ণ result-এর মতো না লাগে।

#### ধাপ E — Final AI Reasoning (`matching_ranking.py`)
- **মডেল:** `gemini-3.1-flash-lite` (Google Gen AI SDK দিয়ে, `GeminiStructuredLLM`-এর মধ্য দিয়ে) — একমাত্র LLM provider বর্তমানে সংযুক্ত।
- **যা পাঠানো হয়:** ছাত্রের প্রোফাইল (email/phone **বাদ দিয়ে**) + প্রতিটা candidate-এর ডেটা (`apply_url` **বাদ দিয়ে**, যাতে মডেল কখনো raw URL prose-এ বসাতে না পারে)। প্রতিটা candidate-এ থাকে: university নাম, alumni story (থাকলে), raw scraped chunk, `meets_threshold` flag, source (`alumni`/`approved_corpus`/`fallback`)।
- **যা ফেরত আসে:** একটা opening message, প্রতিটা candidate-এর জন্য itemized breakdown (course, entry requirement, English requirement, বাজেট, scholarship, intake, overall-fit লাইন), একটা closing advice, আর optional একটা data-quality note।
- **কঠোর grounding নিয়ম:** কোনো candidate সম্পর্কে কিছু বলা যাবে শুধু যদি তার নিজের chunk/story-তে সেটা স্পষ্টভাবে লেখা থাকে — কখনো কিছু বানানো যাবে না। ছাত্রের নিজের পছন্দ কখনো "প্রমাণ" হিসেবে গণ্য হয় না যে কোনো ইউনিভার্সিটি সেটা কাভার করে।
- **Tone নিয়ম:** রোবোটিক/corporate শব্দ ("threshold", "cohort", "leverage", "optimal fit") নিষিদ্ধ; "perfectly" শব্দটা কোনো requirement comparison-এ কখনো ব্যবহার করা যাবে না; `meets_threshold=true`-তে hedging ভাষা ("stretch", "worth keeping in mind") নিষিদ্ধ, `meets_threshold=false`-তে নিশ্চিত-শোনানো ভাষা নিষিদ্ধ।
- **কোড-স্তরে self-correction (শুধু prompt-নির্ভর না):** `gemini-3.1-flash-lite` মাঝে মাঝে এই নিয়ম ভাঙে। কোড নিজেই প্রতিটা candidate-এর justification টেক্সট স্ক্যান করে নির্দিষ্ট violation phrase খোঁজে; পেলে **পুরো LLM কলটা একবার আবার চেষ্টা করে**; আবার ভাঙলে, শুধু সেই "overall fit" লাইনটা deterministic ভাবে ঠিক করে দেয় (alumni precedent থাকলে সেটার ওপর ভিত্তি করে) — কখনো নিজে-বিরোধী উত্তর সত্যিকারের ছাত্রকে দেখায় না।

#### Near-Miss Advisor (`matching_advisor.py`, `matching_near_miss.py`) — যখন কোনো strong match নেই

Deterministic gap-খোঁজা লজিক প্রথমে চলে (`_cgpa_gap` — শুধু যখন `min_cgpa_required > 10`, অস্পষ্ট স্কেল না; `_ielts_gap`/`_pte_gap` — শুধু exact test-type মিললে, কোনো cross-conversion নেই)। এটা শুধু **fixed constraint** (দেশ, budget) দিয়ে candidate pool খোঁজে, academic requirement দিয়ে না — যাতে একটা real gap হিসাব করা যায়, exclude না করে। সেরা ৫টা candidate (`NEAR_MISS_MAX_CANDIDATES = 5`) worst-gap অনুযায়ী সাজানো হয়।

এরপর একটা আলাদা LLM কল (`ADVISOR_SYSTEM_PROMPT`) সেই gap-গুলো নিয়ে মানুষের-মতো উপদেশ লেখে (opening message + advice + closing advice)। এই কল fail করলে (rate limit, provider error) `None` রিটার্ন হয় — কখনো পুরো no-match response ভেঙে দেয় না। এখানেও email/phone/apply_url বাদ দেওয়া হয়।

### ২.৪ Result Delivery — OTP Email Verification Gate

ফলাফল দেখানোর আগে ছাত্রকে email OTP verify করতে হয় (`backend/app/services/otp.py`, Redis-backed, **fail-closed**, মানে Redis down থাকলে verification block হয়ে যায়, silently bypass হয় না):
- কোড ১০ মিনিট বৈধ (`CODE_TTL_SECONDS = 600`)
- Resend করতে হলে ৬০ সেকেন্ড অপেক্ষা করতে হয় (`RESEND_COOLDOWN_SECONDS`), দিনে সর্বোচ্চ ৫ বার (`MAX_RESENDS_PER_DAY`)
- সর্বোচ্চ ৫ বার ভুল কোড দেওয়া যাবে (`MAX_ATTEMPTS`)
- verify হয়ে গেলে ২৪ ঘণ্টা মনে রাখা হয় (`VERIFIED_TTL_SECONDS = 86400`)
- কোড তৈরি হয় `secrets.randbelow` দিয়ে (cryptographically secure, সাধারণ `random` না)
- ইমেইল পাঠানোর জন্য প্রথমে EmailJS, fail করলে Resend (fallback)

---

## ৩. Alumni Pipeline

Admin স্টাফ পুরনো ছাত্রদের ডকুমেন্ট (certificate, transcript, SOP, CV, recommendation letter) আপলোড করে; একটা bulk-upload কল = একটা batch = পরে একটা review (Sprint 5 redesign, `docs/alumni-ui.md`)।

**৩-Pass পাইপলাইন:**
1. **PII redaction (deterministic, কোনো LLM দেখার আগেই)** — `app/services/pii.py`: regex দিয়ে email, phone, URL, DOB, "D/O"-টাইপ relation-connector লাইন, "certify that... awarded to..."-টাইপ certificate phrase বাদ দেওয়া হয়। raw ফাইল কখনো storage-এ যায় না — শুধু redacted টেক্সট persist হয়।
2. **Structured extraction (LLM, প্রতি ফাইল আলাদা)** — `alumni_staging` টেবিলে row, প্রতিটা ফাইলের নিজস্ব `extracted_profile`।
3. **AI merge (প্রতি batch-এ একবার)** — `app/services/alumni_merge.py`: certificate/transcript-কে degree-fact bundle-এর জন্য authoritative ধরা হয়, SOP/CV/recommendation letter-কে supplementary। "Bundle" ফিল্ডগুলো (major, degree level, CGPA, grade descriptor, completion year) সবসময় **একটা winning document থেকে একসাথে** নেওয়া হয়, বিভিন্ন ডকুমেন্ট থেকে মিশিয়ে না। `_has_genuine_conflict()` সত্যিকারের বিরোধ থাকলে flag করে (case-insensitive string compare)।

Review Modal-এ **কোনো ফিল্ড বাধ্যতামূলক না** — স্টাফ যেকোনো ফিল্ড খালি রেখেই save করতে পারে। Store হওয়ার পরে `alumni_profiles` টেবিলে final row তৈরি হয়, আর `raw_success_story_text` (AI-লেখা গল্প, শুধু **confirmed anonymized** প্রোফাইল থেকে, raw ডকুমেন্ট থেকে না) Pinecone alumni index-এ embed হয়।

**Pinecone alumni metadata-য় শুধু `alumni_id` থাকে** — কখনো GPA/IELTS/budget এসব ফিল্ড যোগ হয় না (CLAUDE.md নিয়ম) — কারণ vector metadata সহজে leak/misuse হতে পারে; আসল ডেটা শুধু Postgres-এ, `alumni_id` দিয়ে lookup করা হয়।

**OCR:** scan করা PDF-এর জন্য fallback লোকাল Tesseract engine (Google Vision না — Vision-এ billing/API gate সমস্যা হওয়ায় explicit reject করা হয়েছিল, ২০২৬-০৭-১৭)।

**Hard delete:** right-to-erasure request-এ পুরো alumni profile ডিলিট করা যায় — batch row cascade হয় না, শুধু unlink হয় (`alumni_id` কলাম NULL হয়ে যায়), কারণ batch row-এ নিজস্ব কোনো PII নেই (আগেই redacted)।

---

## ৪. Admin Panel + RBAC

**Auth:** Session-based (`backend/app/core/admin_auth.py`) — Redis-এ session, পাসওয়ার্ড Argon2 দিয়ে হ্যাশ করা। প্রতিটা প্রোটেক্টেড API কল **প্রতিবার** সত্যিকারের DB lookup করে permission check করে (`require_permission(key)`) — cache করা বা JWT-এর ভেতরে বসানো claim না, তাই permission revoke সাথে সাথে effective হয়।

**Permission model:** `resource:action` ফরম্যাট, বর্তমানে **৯টা real key** (`app/services/admin_roles.py::ALL_PERMISSION_KEYS`):
`universities:read`, `universities:write`, `alumni:read`, `alumni:write`, `records:read`, `leads:read`, `leads:review`, `admin:manage_users`, `files:write`।

একটা `admin` role সব ৯টা key নিয়ে seed করা আছে। নতুন role (যেমন ভবিষ্যতে "counsellor") বানাতে শুধু `admin_roles`-এ নতুন row + `admin_role_permissions`-এ subset key লাগবে, কোনো schema পরিবর্তন লাগবে না।

Admin frontend-এর Access Control পেজে (`app/settings/access-control/page.tsx`) role list আর permission checkbox — দুটোই backend-এর **সত্যিকারের live লিস্ট** থেকে চালিত (`GET /admin-management/permissions`), কোনো hardcoded ফ্রন্টএন্ড লিস্ট থেকে না। একটা frontend-only label/group ম্যাপ (`permissionLabels.ts`) শুধু দেখতে সুন্দর নাম আর thematic grouping (Workspace/Data/Administration) দেয় — backend চিনতে না পারলেও নতুন key স্বয়ংক্রিয়ভাবে "Other" group-এ raw key-ভিত্তিক ফলব্যাক লেবেল নিয়ে দেখা যায়, কখনো silently hidden হয় না।

**Rate limiting** (`app/services/rate_limit.py`, IP-ভিত্তিক, Redis sliding window):
| রুট | সীমা |
|---|---|
| `/matching/search` | ২০ বার / ১০ মিনিট |
| `/widget/submit-documents` | ৫ বার / ১০ মিনিট |
| Admin login | ১০ বার / ১০ মিনিট |
| Admin password reset | ১০ বার / ১০ মিনিট |
| Gemini LLM কল | ১২ বার / মিনিট (sliding window) |

**Bootstrap account:** প্রথম deploy-এ migration `a1c7e5f92d34` `BOOTSTRAP_ADMIN_EMAIL`/`BOOTSTRAP_ADMIN_PASSWORD` দিয়ে একটা account বানায় (শুধু `admin_users` টেবিল খালি থাকলে, তাই এটা প্রতি deploy-এ no-op)। প্রথমবার login করে তখনই একটা real personal account বানিয়ে বুটস্ট্র্যাপটা disable করে দিতে হয়।

**CRM Integration** — এটা admin panel-এর session auth থেকে **সম্পূর্ণ আলাদা সিস্টেম** (`docs/crm-integration.md`): `CRM_SHARED_SECRET` দিয়ে `/crm/*` এবং `/submissions/*/verify` রুট গেট করা হয়, admin frontend এই secret আর ব্যবহার করে না (২০২৬-০৮-০৩ RBAC migration-এর পর থেকে)।

---

## ৫. File Storage — Cloudflare R2

`backend/app/services/file_storage.py` — `minio` লাইব্রেরি দিয়ে (boto3 না, §৯ দেখুন)। এন্ডপয়েন্ট: `{account_id}.r2.cloudflarestorage.com`, region `"auto"`।

- সর্বোচ্চ আপলোড সাইজ: **২৫ MB** (`MAX_UPLOAD_BYTES`)
- আপলোড হলে random `uuid4` key তৈরি হয় (original filename রাখা হয় না, শুধু extension), তাই কোনো filename-based collision বা PII leak হয় না
- ৫টা env var-এর যেকোনো একটা ফাঁকা থাকলে (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME`, `R2_PUBLIC_BASE_URL`) `FileStorageNotConfiguredError` raise হয় — silently fail করে না
- এটা widget document-upload path (student-এর নিজের ফাইল) ব্যবহার করে। **পুরনো** university PDF path আলাদা — সেটা এখনো local Docker volume-এ থাকে (`PDF_STORAGE_DIR`), production-এও cloud object storage-এ যায়নি (স্বীকৃত gap, `DEPLOY.md`)।

---

## ৬. আর্কিটেকচার সিদ্ধান্ত ও কেন (`docs/roadmap.md` থেকে)

| সিদ্ধান্ত | কেন |
|---|---|
| Delete-এ Pinecone আগে, Postgres পরে | উল্টো ক্রমে করলে orphaned vector তৈরি হতে পারে যেটা কোনো row ট্র্যাক করে না |
| Restore chunk resurrect করে না, নতুন scrape লাগে | Stale ডেটা protection — flag করা সময়ের মধ্যে ইউনিভার্সিটি নিজেই তথ্য পরিবর্তন করে ফেলতে পারে |
| Alumni Pinecone metadata-য় শুধু `alumni_id` | GPA/IELTS-এর মতো sensitive ফিল্ড vector metadata-য় রাখলে leak/misuse-এর ঝুঁকি বাড়ে |
| 4-category matrix, single-route না | একটা ছাত্র একসাথে একাধিক ক্যাটাগরিতে পড়তে পারে (roadmap §9.6-এর real বাগ থেকে fix) |
| boto3 থেকে minio-তে সরানো | boto3 real installed size ২২.৬২ MB (৭৬% ছিল ৪৩১টা AWS সার্ভিসের ডেফিনিশন, যেগুলো এই প্রজেক্ট কখনো ব্যবহার করে না, শুধু S3 লাগে) — minio+pycryptodome-এর নেট-নতুন সাইজ ৭.৩৯ MB, ১৫.২৩ MB প্রকৃত reduction |
| PyMuPDF শুধু dev dependency | Production-এ এর ৫২.৭১ MB সাইজ লাগে না — শুধু টেস্ট ফিক্সচার বানাতে ব্যবহার হয় |
| Widget-এ Preact + valibot (React/Zod না) | Widget ছাত্রের ব্রাউজারে সরাসরি লোড হয় — bundle size সবচেয়ে গুরুত্বপূর্ণ metric |
| Admin RBAC সেশন-ভিত্তিক, প্রতি কলে DB lookup | Permission revoke সাথে সাথেই effective হওয়া দরকার, cached claim না |
| OTP verification fail-closed | Redis down হলে verification block হওয়া উচিত, silently bypass না |
| Approved-recommendations ৩য় tier alumni-র কোড পুনর্ব্যবহার করে | Shape কাছাকাছি হওয়ায় একই hard-filter/closeness-check লজিক পুনরায় লেখার দরকার নেই |

---

## ৭. সৎ সীমাবদ্ধতা ও পরিচিত সমস্যা (`docs/roadmap.md` §৯ থেকে)

এগুলো লুকানো হচ্ছে না — ডেভেলপমেন্ট টিম নিজেরাই এগুলো ডকুমেন্ট করে রেখেছে:

- **Cutover-এ Excel-source chunk retire হয় না (CONFIRMED বাগ, §9.14):** একই ইউনিভার্সিটি আবার scrape হলে পুরনো Excel-import chunk ডুপ্লিকেট হয়ে থেকে যায়।
- **Alumni-precedent শুধু topic-similarity-তে match হতো (CONFIRMED trust/safety বাগ, §9.16, একই দিনে fix হয়েছে):** এখন CGPA/English closeness margin যোগ করা হয়েছে (§২.৩ দেখুন)। কিন্তু বর্তমান live ডেটায় বাকি একমাত্র real alumnus-এর CGPA NULL, তাই এখন real `meets_threshold=True` alumni match বাস্তবে সম্ভব না যতক্ষণ না আরও alumni ডেটা যোগ হয়।
- **`work_experience.field` API accept করে কিন্তু কোথাও persist হয় না (§9.18, পুরো সিস্টেমজুড়ে):** স্টোর করার লজিক এখনো লেখা হয়নি।
- **University match threshold (0.85) বড় sample-এ re-verify হয়নি (§9.11):** বর্তমান dominant thin-content ইউনিভার্সিটিগুলোর ওপর নতুন করে calibrate করা প্রয়োজন, prioritized ব্যাকলগ আইটেম হিসেবে চিহ্নিত।
- **nginx-এ কোনো default_server catch-all নেই (§9.20)।**
- **celery-worker healthcheck সবসময় "unhealthy" দেখায়, যদিও আসলে কাজ করছে (§9.21)** — Docker health status ভুল রিপোর্ট করে, actual functionality প্রভাবিত হয় না।
- **Widget-এ `contactError` কম্পিউট হয় কিন্তু কখনো UI-তে দেখানো হয় না (§9.23, এখনো open)।**
- **`ANTHROPIC_API_KEY`/`ANTHROPIC_MODEL` env var leftover আছে (§9.25):** Anthropic SDK পুরোপুরি সরানো হয়েছে কোড থেকে (roadmap-এর সাম্প্রতিক refactor), কিন্তু `.env.prod.example`-এ পুরনো লাইনগুলো এখনো আছে — শুধু ডকুমেন্টেশন-স্তরের leftover, কার্যকরী প্রভাব নেই।
- **MongoDB বর্তমানে সংযুক্ত থাকলেও logs-এর জন্য active ব্যবহার হচ্ছে না** (stack-এ আছে ভবিষ্যতের জন্য, কিন্তু বর্তমান কোড এতে সক্রিয়ভাবে লিখছে না — সরাসরি কনফার্ম করতে হলে `app/services/`-এ mongo write call আছে কিনা আলাদাভাবে চেক করা দরকার)।
- **কোনো HTTPS/TLS নেই এখনো (`DEPLOY.md`, "Known gaps"):** production সাইট বর্তমানে plain port 80-এ চলে।
- **পুরনো university-PDF storage path cloud-এ নেই:** Widget document-upload R2 ব্যবহার করে, কিন্তু university PDF-গুলো এখনো local Docker volume-এ (`pdf_storage_prod`), তাই VPS হারালে সেই ফাইলগুলো হারিয়ে যাবে (ডেটাবেসে ঠিকানা থাকবে, ফাইল না)।
- **`admin_role_permissions`-এর initial migration-এ 7টা key seed করার একটা পুরনো কমেন্ট আছে schema.sql-এ, কিন্তু বর্তমান কোডে real key সংখ্যা ৯টা** — migration নিজেই একটা historical snapshot (ইচ্ছাকৃতভাবে কোড-পরবর্তী পরিবর্তনের সাথে sync থাকে না), তাই এটা কোনো বাগ না, কিন্তু presentation-এ "৯টা permission key" বলাই সঠিক (live `ALL_PERMISSION_KEYS` অনুযায়ী)।

---

## ৮. ডেটাবেস স্ট্রাকচার (ER ডায়াগ্রামের জন্য) — `docs/schema.sql` থেকে

### মূল এনটিটি ও তাদের সম্পর্ক

**University ক্লাস্টার:**
- `university_metadata` (PK: `master_university_id`) — মূল রেকর্ড। গুরুত্বপূর্ণ ফিল্ড: `min_ielts_required`, `min_pte_required`, `min_cgpa_required`, `average_tuition_fee_annual_gbp`, `scholarship_available`, `country`, `city`, `data_source` (scraped/excel_import), `apply_url`। **প্রায় সব requirement ফিল্ড nullable — NULL মানে কখনো confirm করা হয়নি**।
  - `university_whitelist_urls` (FK → university_metadata, CASCADE) — scrape করার জন্য অনুমোদিত URL, status: active/removed
  - `university_pdf_sources` (FK → university_metadata, CASCADE) — আপলোড করা PDF
    - `university_pdf_sections` (FK → both pdf_sources ও university_metadata, CASCADE) — PDF-কে heading অনুযায়ী ভাগ করা অংশ
  - `university_chunks` (FK → university_metadata, CASCADE; ঐচ্ছিক FK → pdf_sources, pdf_sections) — Pinecone vector-এর সাথে ১:১ (chunk_id সরাসরি vector id)। `status`: staging/scraped/flagged। `pinecone_status`: synced/orphaned।
  - `university_metadata_staging` (FK → university_metadata, CASCADE) — এক row প্রতি প্রস্তাবিত ফিল্ড পরিবর্তন

**Alumni ক্লাস্টার:**
- `alumni_batches` (PK: `batch_id`) — এক batch = এক review ইউনিট। `review_status`: pending_review/reviewed/stored। `confirmed_profile` (JSONB), `ai_merged_profile` (JSONB)।
  - `alumni_staging` (FK → alumni_batches, CASCADE) — এক row প্রতি আপলোড করা ফাইল। `redacted_text`, `extracted_profile` (JSONB)
  - → `alumni_profiles` (FK, কিন্তু ON DELETE CASCADE **নেই** — ইচ্ছাকৃত, শুধু unlink হয়) — final confirmed record। প্রচুর nullable ফিল্ড (CGPA, English test, নাগরিকত্ব ইত্যাদি — কোনোটাই বাধ্যতামূলক না)। `pinecone_status`: synced/orphaned।

**Student submission ক্লাস্টার:**
- `student_submissions` (PK: `submission_id`) — document-upload flow-এর মূল রেকর্ড। Document-derived ফিল্ড (previous_major, cgpa ইত্যাদি) + student-filled ফিল্ড (desired_course, budget_annual_gbp, preferred_countries ইত্যাদি)
  - `student_submission_recommendations` (FK → submissions ও university_metadata, উভয় CASCADE) — এক row প্রতি recommended university (ভবিষ্যতের Stage 2-এর জন্য, বর্তমানে খালি)
  - `student_submission_ai_responses` (FK → submissions, CASCADE) — পুরো real `MatchResult` JSON blob, এক submission-এ একাধিক row হতে পারে (প্রতিটা "Try again" নতুন row)
  - `student_submission_contacts` (PK = FK, 1:1) — নাম/ইমেইল/ফোন (counsellor-facing PII)
  - `student_submission_documents` (FK → submissions, CASCADE) — raw আপলোড করা ফাইল (alumni pipeline-এর বিপরীতে, এখানে raw ফাইল **রাখা হয়**, কারণ এগুলো live ছাত্রের নিজের ডকুমেন্ট, তৃতীয় পক্ষের historical record না)

**৩য়-tier corpus:**
- `approved_recommendations` (FK → student_submission_ai_responses ও student_submissions, উভয় CASCADE; FK → university_metadata) — এক row প্রতি (approved response, সেই response-এর একটা candidate university)। `alumni_profiles`-এর মতো shape, matching কোডের একই hard-filter path পুনর্ব্যবহার করার জন্য।

**Admin RBAC ক্লাস্টার:**
- `admin_roles` (PK: `role_id`) → `admin_role_permissions` (FK, CASCADE, composite PK role_id+permission_key) → `admin_users` (FK → admin_roles)

### ER ডায়াগ্রামের সংক্ষিপ্ত সম্পর্ক-তালিকা
```
university_metadata 1───* university_whitelist_urls
university_metadata 1───* university_pdf_sources 1───* university_pdf_sections
university_metadata 1───* university_chunks (ঐচ্ছিক pdf_sources/pdf_sections লিংক)
university_metadata 1───* university_metadata_staging

alumni_batches 1───* alumni_staging
alumni_batches *───1 alumni_profiles (unlink-only, cascade না)
alumni_profiles *───1 university_metadata

student_submissions 1───* student_submission_recommendations *───1 university_metadata
student_submissions 1───* student_submission_ai_responses
student_submissions 1───1 student_submission_contacts
student_submissions 1───* student_submission_documents

student_submission_ai_responses 1───* approved_recommendations *───1 university_metadata
student_submissions 1───* approved_recommendations

admin_roles 1───* admin_role_permissions
admin_roles 1───* admin_users
```

---

## ৯. প্রকৃত পরিমাপকৃত সংখ্যা

- **Widget bundle size (real build দিয়ে confirmed, `docs/widget-embed-guide.md`):** ~২০৮ KB (unminified), **~৫৪ KB gzipped** — কোনো আলাদা CSS ফাইল নেই, সব একসাথে inject হয়।
- **Backend dependency weight-audit (২০২৬-০৮-০৯, `backend/pyproject.toml`-এর নিজস্ব কমেন্ট থেকে, real পরিমাপ):**
  - boto3 + botocore + s3transfer + jmespath (পুরনো): **২২.৬২ MB**, যার ৭৬% ছিল ৪৩১টা AWS সার্ভিসের JSON ডেফিনিশন যেগুলো এই প্রজেক্ট কখনো ব্যবহার করে না
  - minio + pycryptodome (নতুন, net-new): **৭.৩৯ MB**
  - **নেট reduction: ১৫.২৩ MB**
  - PyMuPDF (production থেকে সরিয়ে dev-only করা হয়েছে): **৫২.৭১ MB**
- **University dataset (বর্তমান বাস্তব ডেটাসেট, `matching_ranking.py`-এর কমেন্ট থেকে):** ২৪২টা real ইউনিভার্সিটি, ৩০২টা real chunk (calibration-এর সময়কার সংখ্যা — বর্তমানে বেশি হতে পারে, live count DB থেকে verify করা উচিত)।
- **Real alumni count (§৯.১৬-এর সময়, roadmap থেকে):** মাত্র ৩ জন real alumnus calibration-এর সময় ছিল, তার মধ্যে বর্তমানে ১ জন বাকি আছে যার CGPA রেকর্ড নেই।

> **নোট:** Docker image size বা frontend admin panel-এর bundle size এই সেশনে সরাসরি পরিমাপ করা হয়নি — উপরের সংখ্যাগুলো শুধু সেইগুলো যেগুলো কোডের মধ্যে ইতিমধ্যে real measurement হিসেবে documented আছে। যদি presentation-এ Docker/admin-bundle সংখ্যা লাগে, সেটা আলাদাভাবে লাইভ পরিবেশে মেপে নেওয়া দরকার (অনুমান না করে)।

---

*এই ডকুমেন্টের প্রতিটা তথ্য ২০২৬-০৮-১০ তারিখে সরাসরি রিপোজিটরির বাস্তব কোড ও ডকুমেন্টেশন থেকে পড়ে যাচাই করা হয়েছে: `backend/app/services/widget.py`, `widget_threshold.py`, `widget_matrix.py`, `widget_schema.py`, `matching.py`, `matching_filters.py`, `matching_constants.py`, `matching_retrieval.py`, `matching_ranking.py`, `matching_advisor.py`, `matching_near_miss.py`, `alumni_merge.py`, `pii.py`, `file_storage.py`, `admin_auth.py`, `admin_roles.py`, `otp.py`, `rate_limit.py`, `llm_rate_limiter.py`, `core/config.py`, `backend/pyproject.toml`, `frontend/admin/package.json`, `frontend/widget/package.json`, `docs/architecture.md`, `docs/schema.sql`, `docs/roadmap.md`, `docs/crm-integration.md`, `docs/widget-embed-guide.md`, `DEPLOY.md`, `docker-compose.prod.yml`, `.env.prod.example`।*
