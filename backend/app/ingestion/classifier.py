import re
from typing import List

_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("HR & People", ("leave", "pto", "vacation", "employee", "onboarding", "payroll", "benefits", "handbook", "hiring", "hr", "attendance", "appraisal")),
    ("Legal & Compliance", ("agreement", "contract", "nda", "liability", "indemnity", "termination", "gdpr", "hipaa", "compliance", "terms", "arbitration", "governing law")),
    ("Finance & Billing", ("invoice", "billing", "budget", "expense", "reimbursement", "tax", "gst", "revenue", "arr", "fiscal", "payment", "accounting")),
    ("Engineering & IT", ("architecture", "api", "endpoint", "database", "docker", "kubernetes", "sla", "uptime", "deployment", "sdk", "microservice", "latency")),
    ("Security & Audit", ("security", "soc2", "iso27001", "encryption", "access control", "password", "mfa", "vulnerability", "audit", "firewall", "zero trust")),
    ("Sales & Operations", ("proposal", "pricing", "quotation", "rfp", "sla", "customer", "onboarding", "roadmap", "kpi", "vendor", "procurement")),
]


def classify_document_tags(filename: str, text_sample: str, max_tags: int = 3) -> List[str]:
    """
    Classifies a document into up to `max_tags` enterprise categories using
    filename and extracted content signals.
    """
    haystack = f"{filename} {text_sample[:4000]}".lower()
    scores: list[tuple[int, str]] = []

    for label, keywords in _CATEGORY_RULES:
        hits = 0
        for kw in keywords:
            if re.search(rf"\b{re.escape(kw)}\b", haystack):
                hits += 1
        if hits > 0:
            scores.append((hits, label))

    scores.sort(key=lambda item: item[0], reverse=True)
    tags = [label for _, label in scores[:max_tags]]
    return tags or ["General"]

