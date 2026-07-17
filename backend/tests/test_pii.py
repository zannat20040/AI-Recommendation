"""Pass-1 PII stripping — the hard requirement: no name/email/phone survives."""

from app.services.pii import (
    detect_names,
    extract_email_key,
    redact_filename,
    redact_pii,
    scan_pii,
)

RESUME = """Rahim Uddin Chowdhury
Email: rahim.chowdhury93@gmail.com
Phone: +880 1712-345678
LinkedIn: linkedin.com/in/rahim-chowdhury
Address: House 12, Road 5, Dhanmondi, Dhaka

OBJECTIVE
Rahim is a Computer Science graduate (CGPA 3.42/4.00) with 2 years of
experience as a software engineer. Mr. Chowdhury completed IELTS with an
overall band of 6.5. RAHIM UDDIN CHOWDHURY previously applied for a
Canadian visa which was rejected in 2024. Budget: 14,000 GBP per year.
"""


def test_redaction_removes_every_identifier() -> None:
    result = redact_pii(RESUME)

    assert "rahim.chowdhury93@gmail.com" not in result.text
    assert "1712-345678" not in result.text
    assert "linkedin.com/in" not in result.text.lower()
    assert "Dhanmondi" not in result.text  # labeled Address line value redacted
    # the header name, every casing, and each name token alone
    lowered = result.text.lower()
    assert "rahim" not in lowered
    assert "chowdhury" not in lowered
    assert result.redactions >= 8


def test_redaction_keeps_the_profile_facts() -> None:
    result = redact_pii(RESUME)

    assert "CGPA 3.42/4.00" in result.text
    assert "IELTS" in result.text
    assert "6.5" in result.text
    assert "2 years" in result.text
    assert "14,000 GBP" in result.text
    assert "Canadian visa" in result.text
    assert "rejected in 2024" in result.text


def test_labeled_lines_keep_labels_and_lose_values() -> None:
    result = redact_pii("Date of Birth: 12 March 1999\nPassport No: AB1234567\n")

    assert "Date of Birth: [REDACTED]" in result.text
    assert "12 March 1999" not in result.text
    assert "AB1234567" not in result.text


def test_plain_paragraph_header_is_not_treated_as_a_name() -> None:
    text = "career objective\nSeeking a challenging role in data science."

    result = redact_pii(text)

    assert result.text == text  # lowercase header -> not a name, nothing redacted


def test_phone_redaction_does_not_eat_numeric_facts() -> None:
    result = redact_pii("CGPA 3.42, tuition 14000 GBP, IELTS 6.5, call +8801712345678 now")

    assert "[PHONE]" in result.text
    assert "+8801712345678" not in result.text
    assert "3.42" in result.text
    assert "14000" in result.text


def test_scan_pii_finds_email_phone_url() -> None:
    findings = scan_pii("write to jane.d@uni.edu or call +44 7700 900123, github.com/janed")

    assert any("@" in finding for finding in findings)
    assert any("7700" in finding for finding in findings)
    assert any("github" in finding.lower() for finding in findings)


def test_scan_pii_is_quiet_on_clean_profile_text() -> None:
    assert scan_pii("Computer Science, CGPA 3.4, IELTS 6.5, budget 14000 GBP") == []


def test_redact_filename_strips_embedded_email_but_keeps_the_rest() -> None:
    result = redact_filename("jane.doe@example.com_CV.docx")

    assert "jane.doe@example.com" not in result
    assert "[EMAIL]" in result
    assert result.endswith("_CV.docx")


def test_redact_filename_is_unchanged_when_nothing_to_redact() -> None:
    assert redact_filename("transcript.pdf") == "transcript.pdf"


def test_extract_email_key_finds_and_lowercases_the_first_email() -> None:
    assert extract_email_key("Jane.DOE@Example.COM_CV.docx") == "jane.doe@example.com"


def test_extract_email_key_is_none_without_an_email() -> None:
    assert extract_email_key("transcript.pdf") is None


# ── third-party names: recommender signature blocks, D/O relation pairs ──


def test_recommender_name_in_a_signature_block_is_redacted() -> None:
    letter = """To Whom It May Concern,

I am writing to recommend Shab Noor for admission to your graduate program.

Sincerely,
Dr. Jonathan Reyes
Professor of Computer Science
Gloucestershire University
"""
    result = redact_pii(letter)

    assert "Jonathan Reyes" not in result.text
    assert "Dr. [NAME]" in result.text
    assert "Professor of Computer Science" in result.text  # unrelated text untouched


def test_relation_indicator_redacts_both_names_without_garbling_other_lines() -> None:
    doc = """Nationality: Bangladeshi
Shab Noor D/O Abdul Karim
Permit Number: RP-88213445
Date of Birth: 12-03-1998
"""
    result = redact_pii(doc)

    assert "Shab Noor" not in result.text
    assert "Abdul Karim" not in result.text
    assert "[NAME] D/O [NAME]" in result.text
    # lines before/after the D/O line must survive intact, not get merged in
    assert "Nationality: Bangladeshi" in result.text
    assert "Permit Number: RP-88213445" in result.text
    assert "Date of Birth: [REDACTED]" in result.text


def test_relation_indicator_does_not_swallow_surrounding_lowercase_words() -> None:
    """Real production data: 'this is to certify that Mrs. Shab Noor D/O
    Mr. Javaid Iqbal whom DOB 30 Dec 1995...' -- the connector match must
    stay case-insensitive without making the whole pattern case-insensitive,
    or [A-Z] inside the name-shape starts matching lowercase letters too and
    swallows 'that'/'whom' into the captured name."""
    doc = (
        "This is to certify that Mrs. Shab Noor D/O Mr. Javaid Iqbal whom "
        "DOB 30 Dec 1995 and CNIC 1234567890123 was working as a Manager.\n"
    )

    result = redact_pii(doc)

    assert "that [NAME] D/O [NAME] whom" in result.text
    assert "Shab Noor" not in result.text
    assert "Javaid Iqbal" not in result.text
    assert "30 Dec 1995" not in result.text
    assert "This is to certify that" in result.text  # sentence prose untouched


def test_relation_indicator_handles_son_of_and_wife_of_variants() -> None:
    result = redact_pii("Abdul Karim S/O Rafiq Ahmed\n")
    assert "Abdul Karim" not in result.text
    assert "Rafiq Ahmed" not in result.text

    result = redact_pii("Farida Begum W/O Kamal Hossain\n")
    assert "Farida Begum" not in result.text
    assert "Kamal Hossain" not in result.text


# ── DOB label matching: with and without a colon separator ──


def test_dob_label_without_colon_separator_is_redacted() -> None:
    doc = "Applicant Name: Shab Noor\nD.O.B  12 March 1998\nCourse: MSc Data Science\n"

    result = redact_pii(doc)

    assert "12 March 1998" not in result.text
    assert "D.O.B  [REDACTED]" in result.text
    assert "Course: MSc Data Science" in result.text


def test_dob_label_with_periods_and_colon_is_redacted() -> None:
    result = redact_pii("D.O.B: 12/03/1998\n")

    assert "12/03/1998" not in result.text
    assert "[REDACTED]" in result.text


def test_dob_numeric_dash_format_without_colon_is_redacted() -> None:
    result = redact_pii("Date of Birth 1998-03-12\n")

    assert "1998-03-12" not in result.text


# ── no-space variant of an already-detected name ──


def test_no_space_concatenated_name_variant_is_redacted() -> None:
    doc = """Shab Noor

Computer Science graduate, CGPA 3.60/4.00.
Reference code issued to ShabNoor for the scholarship portal login.
"""
    result = redact_pii(doc)

    assert "ShabNoor" not in result.text
    assert "Reference code issued to [NAME] for" in result.text


def test_no_space_variant_for_a_three_token_name() -> None:
    doc = "Rahim Uddin Chowdhury\n\nSee also: RahimUddinChowdhury and UddinChowdhury below.\n"

    result = redact_pii(doc)

    assert "RahimUddinChowdhury" not in result.text
    assert "UddinChowdhury" not in result.text


# ── detect_names(): pure detection, for batch-wide name sharing ──


def test_detect_names_finds_the_header_name() -> None:
    assert detect_names("Shab Noor\n\nComputer Science graduate.\n") == ["Shab Noor"]


def test_detect_names_finds_relation_pair_and_signature_together() -> None:
    doc = """Shab Noor D/O Abdul Karim

Sincerely,
Dr. Jonathan Reyes
"""
    names = detect_names(doc)

    assert "Shab Noor" in names
    assert "Abdul Karim" in names
    assert "Jonathan Reyes" in names


def test_detect_names_is_empty_for_a_document_with_no_anchored_name() -> None:
    doc = "To Whom It May Concern,\n\nI am writing to recommend the applicant.\n"

    assert detect_names(doc) == []


# ── redact_pii(extra_names=...): batch-wide sharing catches an unanchored
# mention of a name that's only anchored in a SIBLING document ──


def test_extra_names_redacts_a_name_this_document_never_anchors_on_its_own() -> None:
    """The exact real-world gap: a recommendation letter opens 'To Whom It
    May Concern,' (no header name of its own) and mentions the applicant by
    name mid-paragraph -- local detect_names() finds nothing, but the name
    is anchored in a SIBLING document (the CV) in the same batch."""
    letter = """To Whom It May Concern,

I am writing to recommend Shab Noor for admission to your graduate program.
I have supervised Shab Noor for two years.

Sincerely,
Dr. Jonathan Reyes
"""
    assert detect_names(letter) == ["Jonathan Reyes"]  # nothing anchors "Shab Noor" here

    result = redact_pii(letter, extra_names=["Shab Noor"])

    assert "Shab Noor" not in result.text
    assert "recommend [NAME] for admission" in result.text
    assert "supervised [NAME] for two years" in result.text
    assert "Jonathan Reyes" not in result.text  # local detection still applies too


def test_extra_names_does_not_duplicate_redaction_counts_for_a_name_also_found_locally() -> None:
    doc = "Shab Noor\n\nShab Noor graduated with distinction.\n"

    without_extra = redact_pii(doc)
    with_extra = redact_pii(doc, extra_names=["Shab Noor"])

    assert without_extra.text == with_extra.text
    assert without_extra.redactions == with_extra.redactions


# ── certificate/transcript OCR text: title-line false positive, inline
# "certify that"/"awarded to" names, and standalone "D/O <Name>" lines --
# found running the real Tesseract OCR fallback against a synthetic scanned
# certificate in this session; the exact text produced by that run ──

SCANNED_CERTIFICATE_TEXT = (
    "CERTIFICATE OF ACHIEVEMENT\n"
    "This is to certify that Rashed Karim\n"
    "has been awarded MSc Data Science\n"
    "with CGPA 3.85/4.00\n"
    "\n"
    "D/O Abdul Karim\n"
)


def test_certificate_title_line_is_not_treated_as_a_header_name() -> None:
    result = redact_pii("CERTIFICATE OF ACHIEVEMENT\nThis is to certify that Rashed Karim\n")

    assert "CERTIFICATE OF ACHIEVEMENT" in result.text


def test_transcript_title_line_is_also_not_treated_as_a_header_name() -> None:
    result = redact_pii("TRANSCRIPT OF RECORDS\nAwarded to Rashed Karim\n")

    assert "TRANSCRIPT OF RECORDS" in result.text
    assert "Rashed Karim" not in result.text


def test_certify_that_phrase_redacts_the_recipient_name() -> None:
    result = redact_pii("This is to certify that Rashed Karim\nhas completed the course.\n")

    assert "Rashed Karim" not in result.text
    assert "This is to certify that [NAME]" in result.text


def test_awarded_to_phrase_redacts_the_recipient_name() -> None:
    result = redact_pii("This certificate is awarded to Rashed Karim for excellence.\n")

    assert "Rashed Karim" not in result.text
    assert "awarded to [NAME]" in result.text


def test_standalone_do_line_with_no_preceding_name_redacts_the_guardian_name() -> None:
    result = redact_pii("D/O Abdul Karim\n")

    assert "Abdul Karim" not in result.text
    assert "D/O [NAME]" in result.text


def test_full_scanned_certificate_text_from_ocr_session_is_correctly_redacted() -> None:
    """The exact text the real Tesseract OCR fallback produced for a
    synthetic scanned certificate in this session -- title survives, both
    the certificate-sentence name and the standalone D/O name are caught,
    the degree fact and CGPA survive."""
    result = redact_pii(SCANNED_CERTIFICATE_TEXT)

    assert "CERTIFICATE OF ACHIEVEMENT" in result.text
    assert "Rashed Karim" not in result.text
    assert "Abdul Karim" not in result.text
    assert "MSc Data Science" in result.text
    assert "3.85" in result.text
