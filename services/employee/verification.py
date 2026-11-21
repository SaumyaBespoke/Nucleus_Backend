"""Derived verification labels for education and previous employment.

There is no HR verification column on these tables or on nc_employee_document.
Status is derived only from whether a supporting document is linked. Never claim
HR-verified from this helper.
"""

from __future__ import annotations


UNVERIFIED = "unverified"
DOCUMENT_ON_FILE = "document_on_file"


def evidence_verification_status(document_id) -> str:
    """Return a non-HR status based on linked evidence only."""
    if document_id:
        return DOCUMENT_ON_FILE
    return UNVERIFIED
