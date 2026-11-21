import re
from datetime import date

GENDERS = ("Male", "Female", "Other")
BLOOD_GROUPS = ("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-")
MARITAL_STATUSES = ("Single", "Married", "Divorced", "Widowed")

_BLOOD_GROUP_ALIASES = {
    "a+": "A+",
    "a positive": "A+",
    "a-": "A-",
    "a negative": "A-",
    "b+": "B+",
    "b positive": "B+",
    "b-": "B-",
    "b negative": "B-",
    "ab+": "AB+",
    "ab positive": "AB+",
    "ab-": "AB-",
    "ab negative": "AB-",
    "o+": "O+",
    "o positive": "O+",
    "0+": "O+",
    "o-": "O-",
    "o negative": "O-",
    "0-": "O-",
}

_GENDER_ALIASES = {
    "male": "Male",
    "m": "Male",
    "man": "Male",
    "female": "Female",
    "f": "Female",
    "woman": "Female",
    "other": "Other",
    "non-binary": "Other",
    "nonbinary": "Other",
}

_MARITAL_ALIASES = {
    "single": "Single",
    "unmarried": "Single",
    "married": "Married",
    "divorced": "Divorced",
    "widowed": "Widowed",
    "widow": "Widowed",
    "widower": "Widowed",
}
RELATIONS = (
    "Spouse",
    "Father",
    "Mother",
    "Son",
    "Daughter",
    "Brother",
    "Sister",
    "Guardian",
    "Friend",
    "Colleague",
    "Other",
)
ID_TYPES = (
    "AADHAAR",
    "PAN",
    "PASSPORT",
    "DRIVING_LICENCE",
    "VOTER_ID",
    "UAN",
    "PF",
    "ESI",
    "PRAN",
)
EXPIRING_ID_TYPES = ("PASSPORT", "DRIVING_LICENCE")
ACCOUNT_TYPES = ("savings", "current")
NOMINEE_SCHEMES = ("PF", "GRATUITY", "INSURANCE")
SCORE_TYPES = ("percentage", "cgpa")
DOCUMENT_TYPES = (
    "PROFILE_PHOTO",
    "ID_PROOF",
    "ADDRESS_PROOF",
    "EDUCATION",
    "EXPERIENCE",
    "CANCELLED_CHEQUE",
    "OTHER",
)
NATIONALITIES = frozenset("""
Afghanistan Albania Algeria Andorra Angola Antigua-and-Barbuda Argentina Armenia Australia Austria Azerbaijan
Bahamas Bahrain Bangladesh Barbados Belarus Belgium Belize Benin Bhutan Bolivia Bosnia-and-Herzegovina Botswana Brazil
Brunei Bulgaria Burkina-Faso Burundi Cabo-Verde Cambodia Cameroon Canada Central-African-Republic Chad Chile China
Colombia Comoros Congo Costa-Rica Croatia Cuba Cyprus Czechia Denmark Djibouti Dominica Dominican-Republic Ecuador
Egypt El-Salvador Equatorial-Guinea Eritrea Estonia Eswatini Ethiopia Fiji Finland France Gabon Gambia Georgia Germany
Ghana Greece Grenada Guatemala Guinea Guinea-Bissau Guyana Haiti Honduras Hungary Iceland India Indonesia Iran Iraq
Ireland Israel Italy Jamaica Japan Jordan Kazakhstan Kenya Kiribati Kuwait Kyrgyzstan Laos Latvia Lebanon Lesotho
Liberia Libya Liechtenstein Lithuania Luxembourg Madagascar Malawi Malaysia Maldives Mali Malta Marshall-Islands
Mauritania Mauritius Mexico Micronesia Moldova Monaco Mongolia Montenegro Morocco Mozambique Myanmar Namibia Nauru
Nepal Netherlands New-Zealand Nicaragua Niger Nigeria North-Korea North-Macedonia Norway Oman Pakistan Palau Palestine
Panama Papua-New-Guinea Paraguay Peru Philippines Poland Portugal Qatar Romania Russia Rwanda Saint-Kitts-and-Nevis
Saint-Lucia Saint-Vincent-and-the-Grenadines Samoa San-Marino Sao-Tome-and-Principe Saudi-Arabia Senegal Serbia
Seychelles Sierra-Leone Singapore Slovakia Slovenia Solomon-Islands Somalia South-Africa South-Korea South-Sudan Spain
Sri-Lanka Sudan Suriname Sweden Switzerland Syria Taiwan Tajikistan Tanzania Thailand Timor-Leste Togo Tonga
Trinidad-and-Tobago Tunisia Turkey Turkmenistan Tuvalu Uganda Ukraine United-Arab-Emirates United-Kingdom
United-States Uruguay Uzbekistan Vanuatu Vatican-City Venezuela Vietnam Yemen Zambia Zimbabwe
""".split())

# Display names use spaces. Hyphens above keep the source readable.
NATIONALITIES = frozenset(name.replace("-", " ") for name in NATIONALITIES)

PRIMARY_PHONE = re.compile(r"^(?:\+91)?[6-9]\d{9}$")
IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
POSTAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-]{2,11}$")
ACCOUNT_NUMBER = re.compile(r"^\d{9,18}$")


def canonical_nationality(value: str) -> str:
    cleaned = " ".join(value.strip().split())
    match = next((name for name in NATIONALITIES if name.lower() == cleaned.lower()), None)
    if match is None:
        raise ValueError("Invalid nationality")
    return match


def canonical_blood_group(value: str) -> str:
    """Normalize spoken/typed blood groups to the stored enum values."""
    cleaned = value.strip().lower()
    for noise in ("blood group", "blood type", "blood"):
        cleaned = cleaned.replace(noise, " ")
    cleaned = " ".join(cleaned.split())
    # Expand short suffixes without touching the word "positive"/"negative".
    tokens = cleaned.replace("+", " +").replace("-", " -").split()
    normalized: list[str] = []
    for token in tokens:
        if token in {"pos", "p"}:
            normalized.append("positive")
        elif token in {"neg", "n"}:
            normalized.append("negative")
        else:
            normalized.append(token)
    cleaned = " ".join(normalized)
    compact = cleaned.replace(" ", "")
    match = _BLOOD_GROUP_ALIASES.get(cleaned) or _BLOOD_GROUP_ALIASES.get(compact)
    if match is None and compact.endswith("positive"):
        match = _BLOOD_GROUP_ALIASES.get(compact[: -len("positive")] + "+")
    if match is None and compact.endswith("negative"):
        match = _BLOOD_GROUP_ALIASES.get(compact[: -len("negative")] + "-")
    if match is None:
        raise ValueError("Invalid blood group")
    return match


def canonical_gender(value: str) -> str:
    cleaned = " ".join(value.strip().lower().split())
    match = _GENDER_ALIASES.get(cleaned)
    if match is None:
        raise ValueError("Invalid gender")
    return match


def canonical_marital_status(value: str) -> str:
    cleaned = " ".join(value.strip().lower().split())
    match = _MARITAL_ALIASES.get(cleaned)
    if match is None:
        raise ValueError("Invalid marital status")
    return match


def validate_primary_phone(value: str) -> str:
    compact = value.strip().replace(" ", "")
    if not PRIMARY_PHONE.fullmatch(compact):
        raise ValueError("mobile_number must be an Indian mobile number")
    return compact


def validate_alternate_phone(value: str | None) -> str | None:
    if value is None:
        return None
    compact = value.strip()
    if compact == "":
        return None
    digits = re.sub(r"\D", "", compact)
    if not 6 <= len(digits) <= 15 or not re.fullmatch(r"[+\d][\d\-\s]{5,18}", compact):
        raise ValueError("alternate_contact_number must be a phone number")
    return compact


def validate_required_phone(value: str) -> str:
    cleaned = validate_alternate_phone(value)
    if cleaned is None:
        raise ValueError("phone is required")
    return cleaned


def validate_ifsc(value: str) -> str:
    cleaned = value.strip().upper()
    if not IFSC.fullmatch(cleaned):
        raise ValueError("ifsc must be 11 characters, with 0 as the fifth character")
    return cleaned


def validate_postal(value: str) -> str:
    cleaned = value.strip()
    if not POSTAL.fullmatch(cleaned):
        raise ValueError("postal code must be 3 to 12 characters")
    return cleaned


def validate_account_number(value: str) -> str:
    cleaned = re.sub(r"\s+", "", value.strip())
    if not ACCOUNT_NUMBER.fullmatch(cleaned):
        raise ValueError("accountNumber must be 9 to 18 digits")
    return cleaned


def normalize_id(id_type: str, id_number: str) -> str:
    raw = (id_number or "").strip()
    if id_type == "AADHAAR":
        compact = re.sub(r"\s+", "", raw)
        if not re.fullmatch(r"[2-9]\d{11}", compact):
            raise ValueError("Aadhaar must be a 12 digit number")
        return compact
    if id_type == "PAN":
        compact = re.sub(r"\s+", "", raw).upper()
        if not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", compact):
            raise ValueError("PAN must match AAAAA9999A")
        return compact
    if id_type == "UAN":
        compact = re.sub(r"\s+", "", raw)
        if not re.fullmatch(r"\d{12}", compact):
            raise ValueError("UAN must be 12 digits")
        return compact
    if id_type == "PF":
        compact = re.sub(r"\s+", "", raw).upper()
        if not re.fullmatch(r"[A-Z0-9/]{5,30}", compact):
            raise ValueError("PF number is invalid")
        return compact
    if id_type == "ESI":
        compact = re.sub(r"\s+", "", raw)
        if not re.fullmatch(r"\d{10}(?:\d{7})?", compact):
            raise ValueError("ESI number must be 10 or 17 digits")
        return compact
    if id_type == "PRAN":
        compact = re.sub(r"\s+", "", raw)
        if not re.fullmatch(r"\d{12}", compact):
            raise ValueError("PRAN must be 12 digits")
        return compact
    if id_type == "PASSPORT":
        compact = re.sub(r"\s+", "", raw).upper()
        if not re.fullmatch(r"[A-Z0-9]{6,12}", compact):
            raise ValueError("Passport number is invalid")
        return compact
    if id_type == "DRIVING_LICENCE":
        compact = re.sub(r"\s+", "", raw).upper()
        if not re.fullmatch(r"[A-Z0-9\-]{8,20}", compact):
            raise ValueError("Driving licence number is invalid")
        return compact
    if id_type == "VOTER_ID":
        compact = re.sub(r"\s+", "", raw).upper()
        if not re.fullmatch(r"[A-Z]{3}[0-9]{7}", compact):
            raise ValueError("Voter id must match AAA9999999")
        return compact
    raise ValueError("Invalid id type")


def validate_http_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned == "":
        return None
    if not cleaned.startswith(("http://", "https://")) or " " in cleaned:
        raise ValueError("URL must start with http:// or https://")
    host = cleaned.split("://", 1)[1]
    if not host or "." not in host.split("/")[0]:
        raise ValueError("URL must include a host")
    if len(cleaned) > 255:
        raise ValueError("URL must be 255 characters or fewer")
    return cleaned


def age_years(dob: date | None, today: date | None = None) -> int | None:
    if dob is None:
        return None
    today = today or date.today()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
