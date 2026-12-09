# SGE AI Counsellor — Demo Presentation Script

The spoken script for the full demo (student interface → counsellor → admin panel →
knowledge base → matching engine), written in the presenter's own mixed Bangla/English.
Every factual claim below was checked against the code on 2026-10-20; §5 lists the
numbers with their source, and §6 lists the things the first draft said that the code
does **not** do, so nobody repeats them in a Q&A.

Companion docs: `docs/architecture.md` (what is running), `docs/crm-integration.md`
(CRM/admin API), `docs/widget-embed-guide.md`.

---

## 1. Introduction

Usually, একজন student যখন বিদেশে higher studies-এর জন্য যেতে চায়, তখন তাকে অনেকগুলো
university website visit করে requirements, tuition fees এবং অন্যান্য details check করতে হয়।
এটা বেশ time-consuming একটা process & sometimes confusing।

এই ঝামেলা এড়াতে অনেক student directly agency বা counsellor-এর help নেয়। But at the end of the
day, counsellor-কেও একই process follow করতে হয় — student-এর profile review করে university
requirements-এর সঙ্গে match করে, finally appropriate advice দিতে হয়।

এই problem solve করার জন্যই আমাদের project **SGE AI Counsellor**, একটি AI-based university
recommendation system, যা student-এর profile অনুযায়ী তাকে quickly suitable university find করতে help করবে।

পুরো system explain করার আগে, চলুন একটা demo দেখে নিই।

---

## 2. Demo walkthrough

### 2.1 Student interface
এটা main interface, basically students use করবে। Student দুইভাবে profile submit করতে পারে:
chat-এর কিছু question-এর answer দিয়ে, অথবা CV / transcript / relevant document upload করে।

- Upload করা যায় **PDF ও DOCX** (TXT-ও চলে)। সব file মিলিয়ে সর্বোচ্চ **২৫ MB** (প্রতি file আলাদা করে না)। ছবি (JPG/PNG) নেওয়া হয় না।
- File upload হলে system text extract করে। **AI-এর কাছে পাঠানোর আগেই** নাম, phone, email-এর মতো sensitive information automatically remove করা হয়।
- Redacted text থেকে AI predefined fields populate করে। Student review করতে পারে, তথ্য যোগ করতে
  পারে, তারপর final submission।
- Submit করার সঙ্গে সঙ্গে recommendation generate হয়। Suitable match না পেলে system requirements
  adjust করে কাছাকাছি university খোঁজে এবং **improvement advice** দেয় (এটা "Advisor note" হিসেবে
  আলাদা box-এ আসে, match card-এর মতো না)।
- প্রতিটি recommended university-র সঙ্গে **apply link** থাকে।
- Reasoning-এর pattern: প্রথমে student-এর profile-এর একটা real positive দিক (থাকলে), তারপর প্রতিটি
  university-র itemised reasoning, শেষে closing advice ও call to action।
- Recommendation-এর AI call fail করলেও university suggestions দেখানো বন্ধ হয় না। শুধু reasoning
  ("Details unavailable for this match right now") আসে না।
- **Account বা email verification ছাড়াই** student short overview দেখতে পারে। Complete report চাইলে
  email দিয়ে PDF report request করে; email-এ PDF-এর **link** যায় (attachment না)।

### 2.2 Counsellor interface
Counsellor-রা CRM-এর সঙ্গে system-এর API সরাসরি integrate করে use করে। CRM
`POST /crm/matches` call করলে **complete (deep) recommendation** সঙ্গে সঙ্গে পায়, কোনো email gate
বা PDF ছাড়া। (Widget সবাইকে short overview দেখায়; full detail পেতে PDF report request করতে হয়।)

### 2.3 Admin panel
Student leads manage করা, তাদের profile ও uploaded files দেখা, এবং তাদের যে recommendations দেওয়া
হয়েছে সেগুলো review করা যায়। Review প্রতিটি university-র জন্য আলাদা: approve অথবা flag।
Counsellor-দের **approved** recommendations পরবর্তীতে matching pipeline-এর knowledge base হিসেবে কাজ করে।

### 2.4 Knowledge base
Recommendation generate করার সময় তিনটি section context হিসেবে কাজ করে:
1. University data
2. Enrolled (alumni) student data
3. Approved recommendation data

### 2.5 University data management
University data add করার দুটি উপায়: website scrape অথবা related PDF upload।

- Website URL দিলে system available routes দেখায়; আমরা দরকারি routes select করে scrape করি। AI scraped
  content থেকে predefined university fields populate করে।
- আগে থেকে record থাকলে updated field **hold করে রাখা হয়** (পুরোনো মান live থাকে)। Admin field-by-field
  review করে accept / edit / keep করলে তারপর live হয়।
- Scraped content chunks-এ ভাগ হয়; raw text ও embedding vector database-এ store হয়, যা semantic
  search ও reasoning-এ কাজে লাগে।

### 2.6 Staging, Live, Cleanup
Incomplete data যাতে production-এ use না হয়, তাই Stage → Live → Cleanup।

- নতুন data প্রথমে **staging**-এ থাকে। Admin review করে **cutover** করলে **live** হয়, তখনই matching-এ
  use হয়। Cutover-এর আগে system check করে scrape error, orphaned vector বা empty batch আছে কি না।
- Cutover-এ Pinecone আগে লেখা ও fetch করে confirm করা হয়, তারপর Postgres commit হয়। তাই আগের valid
  live data safe থাকে।
- কোনো update অর্ধেক হলে (যেমন raw text আছে কিন্তু embedding sync হয়নি) সেটা **orphaned** mark হয়,
  matching-এ যায় না, এবং panel থেকে Retry Sync করা যায়।
- Remove করা / replace হওয়া content **flagged** হয়। Panel user প্রয়োজন অনুযায়ী **Purge** করে
  পুরোপুরি মুছে ফেলতে পারে। Purge ছাড়া কিছু hard-delete হয় না।
- PDF upload-এও একই pipeline: text extraction, chunking, embedding, staging, review, live। (Upload-এর
  সময় শুধু text extract ও store হয়; chunking পরের scrape/processing step-এ হয়।)

### 2.7 Pre-admitted (alumni) student data
CRM থেকে enrolled student-দের documents এনে upload করা যায় (PDF / DOCX / TXT / ZIP)।

- Text extract, sensitive information remove, তারপর AI predefined fields populate করে।
- একই student-এর একাধিক document merge হয়; conflict থাকলে tag করা হয়।
- Panel user ঠিক কোন university ও course-এ enrolled হয়েছে সেই outcome যোগ করেন।
- সবশেষে profile + outcome থেকে semantic profile (success story) তৈরি হয়; raw text ও embedding
  database-এ store হয়। Pinecone-এ শুধু `alumni_id` থাকে, GPA/IELTS/budget না।

### 2.8 Recommendation review
Counsellor-দের approved recommendations থেকে semantic profile তৈরি হয়, raw text ও embedding
database-এ store হয়। এভাবে university data, previous student outcomes ও approved recommendations
— তিনটাই matching pipeline-এর knowledge।

### 2.9 Intake-based courses (automatic)
Data team-এর manual work কমানোর জন্য। আগে CRM থেকে course entries আসত; সেই পথ আর নেই
(Course Entries page আর CRM course import সরানো হয়েছে)।

- University-তে official website আর intake period (যেমন September 2027) দিয়ে এক click-এ
  system নিজে course page খুঁজে বের করে, course ও intake বানায়, আর fees, scholarship,
  accommodation-এর মতো general page থেকে তথ্য প্রতিটা intake-এর সাথে জুড়ে দেয়।
- সব data শুধু **staging**-এ যায়। Human review করে publish না করলে কিছু live হয় না।
- Page thin বা blocked হলে "paste দরকার" দেখায়; admin text paste করে। AI-র quota শেষ হলে run
  থেমে যায়, নিজে আবার চলে (প্রতি ৫ মিনিটে দেখে)।
- **Delete old data** বোতাম: university না মুছে শুধু পুরনো data (পুরনো chunk, PDF, link,
  পুরনো course entries) মোছে। Intake-এর নতুন data থাকে। নাম type করে confirm করতে হয়।
- সীমা (বলে দেওয়া ভালো): Gemini free key ধীর; এক page-এ দুটো entry year থাকলে system অনুমান
  করে না, পড়ে না; অনেক site bot block করে, সেগুলো paste করতে হয়।

---

## 3. Matching engine

এবার core part: Matching Engine। পুরো flow:
**Category classification → Hard filter → Tier 1 → Tier 2 → Tier 3 → Strength check → AI ranking ও reasoning।**

### 3.1 Category classification
Recommendation খোঁজার আগে system student-কে চারটি category-তে classify করে (একসাথে একাধিক হতে পারে):

| Category | কখন |
|---|---|
| A | English test, budget ও preferred country — তিনটাই দেওয়া আছে |
| B | English test score নেই (সমাধান: previous education fully English / MOI accepted / conditional admission pathway) |
| C | Budget অথবা preferred country দেওয়া নেই |
| D | আগে visa rejection আছে |

A ও C কখনো একসাথে হয় না, A ও B-ও না; D যেকোনোটার সঙ্গে আসতে পারে (মোট ৮টি সম্ভাব্য মিশ্রণ)।
Student result screen-এ এই classification-এর ব্যাখ্যা দেখে।

**Matching engine নিজে category আবার হিসাব করে না।** Category শুধু intake ও student-কে জানানোর জন্য।
Filtering হয় student-এর raw তথ্য দিয়ে, উদাহরণ:

- Visa rejection-এর দেশ → সেই দেশের university বাদ।
- Preferred country না থাকলে → country দিয়ে filter হয় না, বাকি requirement দিয়ে খোঁজা হয়।
- Budget না থাকলে → budget দিয়ে filter হয় না।
- English test না থাকলে → IELTS check হয় না। সাথে, student যদি বলে তার আগের পড়াশোনা পুরো English-এ
  (waived) অথবা তার accepted MOI letter আছে, তাহলে যে university স্পষ্টভাবে MOI **নেয় না**
  (`moi_allowed = FALSE`) সেটা বাদ। `moi_allowed` জানা না থাকলে (NULL) বাদ যায় না। Student যদি এর কোনোটাই
  না হয় (conditional admission pathway), তাহলে MOI filter নেই — কোন university এমন pathway চালায় সেই
  তথ্য আমাদের কাছে নেই।

### 3.2 Hard filter
Student-এর profile university requirements-এর সঙ্গে সম্পূর্ণ rule-based logic দিয়ে মেলানো হয়।
**একটা requirement fail করলেই university বাদ।** Requirement-এর data missing (NULL) থাকলে সেই dimension
দিয়ে বাদ দেওয়া হয় না ("জানি না" মানে "আটকাব না")।

| Rule | শর্ত |
|---|---|
| Country | University-র country NULL, অথবা student-এর preferred দেশগুলোর একটা |
| Visa rejection | University-র country rejected দেশের বাইরে |
| Budget | Tuition NULL, অথবা ≤ student-এর budget |
| CGPA | University-র min CGPA percentage scale (>10) হলে student-এর % ≥ সেটা |
| IELTS | Student-এর test IELTS হলে score ≥ university-র min IELTS (PTE/TOEFL cross-convert করা হয় না) |
| MOI | English test নেই এবং student waived/MOI-letter দাবি করলে university-র `moi_allowed` NULL অথবা TRUE |

Tier 1 ও Tier 2-তে বাড়তি: alumnus/approved row-র nationality বা residence student-এর সঙ্গে confirmed
না মিললে বাদ, আর alumnus-এর নিজের CGPA/English ওই university-র **বর্তমান** requirement-ও পূরণ না করলে
(university পরে requirement বাড়ালে) তাকে candidate থেকে বাদ দেওয়া হয়।

### 3.3 Tier 1 — Alumni matching
Hard filter পার হওয়া university-র alumni-দের মধ্যে student-এর সঙ্গে semantic similarity দেখা হয়।
**Similarity ≥ 75%** হলে candidate; এর মধ্যে সেরা **৩টি** (একই university দুবার না)।
৩টি না পেলে বাকি জায়গা Tier 2 দিয়ে, তারপরও কম পড়লে Tier 3 দিয়ে ভরা হয়।

### 3.4 Tier 2 — Approved recommendations
Counsellor-দের approved recommendations ব্যবহার হয়। আগে hard filter, তারপর semantic similarity;
**≥ 75%** হলে candidate। Tier 1-এ কিছু না পেলে এখান থেকে সর্বোচ্চ ৩টি; Tier 1 থেকে কিছু পেলে শুধু
বাকি জায়গা ভরা হয়। (Tier 1 বা Tier 2 fail করলেও request fail হয় না, পরের tier-এ চলে যায়।)

### 3.5 Tier 3 — University raw data
Tier 1 ও 2 যথেষ্ট না হলে hard-filtered university-র raw scraped chunks-এর সঙ্গে student profile মেলানো
হয়, প্রতি university-র সেরা score ধরে। **Threshold 85%**। এটা বেশি রাখা হয়েছে কারণ scraped raw text
noisy, তাই similarity score একা কম ভরসাযোগ্য (code-এ লেখা আছে: precision-biased, retune হবে)।

- Tier 1 ও 2 থেকে কিছুই না এলে এখান থেকে সর্বোচ্চ **৫টি** university।
- বাস্তবে score সাধারণত 0.81–0.84, তাই কেউ 85% পার না করলেও সেরা কয়েকটি দিয়ে তালিকা ভরা হয়
  (সেগুলো "Other option to consider")। না ভরলে প্রায় সব result "no match" হত।

### 3.6 Recommendation strength check (`meets_threshold`)
প্রতিটি candidate কতটা শক্ত, সেটা আলাদাভাবে ঠিক হয়:

- **Alumni / Approved candidate:** student-এর **CGPA** ও **English score** reference profile-এর
  কাছাকাছি কি না দেখা হয় (budget এই check-এ নেই; budget আগেই hard filter-এ মেলানো হয়েছে)।
  - CGPA: student-এর % ≥ reference-এর % − **১০ percentage point**।
  - English: একই test type হলে IELTS ০.৫, PTE ৫, TOEFL ৬ পর্যন্ত কম মানা হয়। তুলনা করার মতো না থাকলে
    English আটকায় না।
  - CGPA না থাকলে (শুধু qualitative grade) বা scale অনুমান করা যায় না, তখন "কাছাকাছি" ধরা হয় না।
- **University candidate (Tier 3):** similarity ≥ 85% হলে strong।

ফল:

| Result | Student কী দেখে |
|---|---|
| Strong (`meets_threshold = true`) | স্বাভাবিক card; AI আত্মবিশ্বাসী ভাষায় "strong, confirmed match" |
| Weaker (`false`) | ধূসর dashed card, উপরে **"Other option to consider"**; AI সৎভাবে "নিশ্চিত মিল না, তবে ভেবে দেখার মতো" |

প্রতিটি card-এর নিচে source label: similar real student-এর outcome / counsellor-approved
recommendation / university data-র সঙ্গে profile মিলিয়ে।

**Strength ranking-এ প্রভাব ফেলে না;** শুধু AI-এর ভাষার confidence ঠিক করে।

### 3.7 কিছুই না মিললে (no match / thin result)
Hard filter-এ কোনো university না টিকলে system fake match দেয় না। বদলে country ও visa ঠিক রেখে
**CGPA, IELTS/PTE ও budget** শিথিল করে কাছাকাছি university খোঁজে এবং প্রতিটির real gap গণনা করে
(যেমন "IELTS আরও ০.৫ লাগবে", "tuition £১৮,০০০, আপনার budget £১২,০০০")। AI শুধু সেই সংখ্যাগুলো ভাষায় লেখে;
gap নিজে বানায় না, ভর্তির গ্যারান্টিও দেয় না। এটা **"Advisor note"**। Result মাত্র ১টি হলেও একই
near-miss advice যোগ হয় (widget-এর normal card-এর নিচে এটা এখনো দেখায় না; PDF report-এ
"Worth Knowing About"-এ যায়)।

### 3.8 Final AI ranking ও reasoning
নির্বাচিত প্রতিটি university-র relevant data chunks থেকে similarity অনুযায়ী **top 15 chunks**
নেওয়া হয় (প্রতি university-র জন্য; ৩০টির pool থেকে, student-এর চাওয়া program-এর সঙ্গে না মেলা chunk-এর
ওজন কমিয়ে)। Chunks + student profile + system prompt AI-তে যায়। AI university-গুলো student-এর জন্য
সবচেয়ে মানানসই ক্রমে সাজায় (কোনো formula নেই, AI-এর বিচার) এবং প্রতিটির পেছনে reasoning লেখে।
AI fail করলে retrieval-এর মূল ক্রমে university তালিকা যায়, reasoning ছাড়া।

পুরো engine তিনটি approach মেশায়: **rule-based filtering + semantic matching + AI-based reasoning।**

---

## 4. Closing line
"Data কখনো সরাসরি live হয় না, personal তথ্য AI-এর আগেই মুছে যায়, আর প্রতিটা recommendation-এর
পেছনে কোন প্রমাণ আছে সেটা student ও counsellor দুজনেই দেখতে পারে।"

---

## 5. Fact sheet (checked against code)

| Fact | Value | Where |
|---|---|---|
| Alumni similarity threshold | 0.75 (was 0.78 until 2026-10-20, see roadmap 9.61) | `core/config.py` `alumni_match_threshold` |
| Approved-recommendation threshold | 0.75 (same setting) | `services/matching.py` `_search_approved_recommendations` |
| University similarity threshold | 0.85 | `core/config.py` `university_match_threshold` |
| Alumni / approved candidates | top 3 | `matching_constants.py` `ALUMNI_TOP_K` |
| University fallback candidates | top 5 (from top 30 chunks, best per university) | `UNIVERSITY_MAX_CANDIDATES`, `UNIVERSITY_RAW_QUERY_TOP_K` |
| CGPA closeness margin | 10 percentage points | `ALUMNI_CGPA_CLOSENESS_MARGIN_PCT` |
| English closeness margins | IELTS 0.5, PTE 5, TOEFL 6 | `ALUMNI_ENGLISH_CLOSENESS_MARGIN` |
| Chunks to the AI | 15 per university (from a pool of 30) | `PER_CANDIDATE_CHUNK_TOP_K`, `PER_CANDIDATE_RERANK_POOL_TOP_K` |
| Near-miss candidates | up to 5 | `NEAR_MISS_MAX_CANDIDATES` |
| Thin result | ≤ 1 candidate → near-miss advice added | `THIN_RESULT_CANDIDATE_COUNT` |
| Search cache | pre-reasoning result only; invalidated per university on any write; 24 h backstop | `search_cache.py` |
| Document types (student upload) | `.pdf .docx .txt` in the picker; backend OCR also reads `.jpg/.jpeg/.png` | `document_text.py`, `UploadFilesStep.tsx` |
| Size limit (student upload) | 25 MB in TOTAL across all files, not per file; enforced in the widget and again server-side (HTTP 413). The admin alumni upload keeps its own 15 MB per file | `student_submissions.py` `STUDENT_MAX_TOTAL_UPLOAD_BYTES`, `UploadFilesStep.tsx` `MAX_TOTAL_UPLOAD_BYTES` |
| Request size at the proxy | nginx allows 50 MB per request, comfortably above the 25 MB total | `nginx.conf` `client_max_body_size` |

---

## 6. Do not claim these (the code does not do them)

1. **"Categories set the filtering requirements."** Matching reads the raw profile, not the category
   result. Visa rejection works because the raw field is used; MOI works because the raw
   `moi_accepted` / `previous_education_fully_english` fields are used (see §3.2).
2. **"Strong if equal or better than the reference; 'Others to consider' if within 5%."** The real
   rule is CGPA within 10 percentage points and English within the margins in §3.6, and *any*
   candidate that is not close is "Other option to consider", however far; budget is not part of it.
3. **"'Others' tag / badge on alternative universities when nothing matches."** The only badge-like
   label is the **"Other option to consider"** line on a ranked card that is not a close match
   (`CandidateCard.tsx`). Near-miss universities from a no-match appear only inside the "Advisor note"
   text.
4. **"Similarity threshold is 79%."** It is 75% (Tier 1 and Tier 2).
5. **"Top 15 chunks overall."** It is top 15 per selected university.
6. **"Counsellors see the complete report in the widget."** The widget is shallow for everyone; deep
   comes from `POST /crm/matches` or the emailed PDF report.
7. **"Students can upload photos/images."** The widget only offers PDF and DOCX (TXT also works) and
   its upload step says "PDF or DOCX". The backend can OCR JPG/PNG, but that is used by the admin
   and CRM upload paths, not offered to students.

### Known gaps worth stating honestly if asked
- MOI filtering only covers students who claim waived/MOI; a "conditional admission pathway" student gets
  no MOI filter because no university field records who runs such a pathway. A university with
  `moi_allowed` unconfirmed (NULL) is never excluded.
- A thin result's near-miss advice is shown in the PDF report but not in the widget's normal result view.
- The 10-point CGPA margin is a reasoned estimate (the alumni corpus was too small to measure), and the
  0.85 university threshold is a precision-biased choice; both are tunable settings.
- Third-party names repeated across *separate* upload calls cannot always be linked by redaction
  (the admin UI warns about it).
