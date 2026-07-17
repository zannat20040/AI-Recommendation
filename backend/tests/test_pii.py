"""Pass-1 PII stripping — the hard requirement: no name/email/phone survives."""

from app.services.pii import extract_email_key, redact_filename, redact_pii, scan_pii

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
