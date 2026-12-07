"""Plain words people use -> the words the rules use.

Written on 2026-12-06 from the DEV questions (eval/dev_questions.jsonl) and
general SNAP vocabulary, before the test set existed. It is query expansion only:
it adds regulatory terms to the search, it never changes what an answer says.
"""
from __future__ import annotations

import re

PLAIN_TO_RULE: list[tuple[str, str]] = [
    (r"\b(fast|faster|quick|quickly|right away|immediately|emergency|urgent|asap|same day)\b",
     "expedited service"),
    (r"\b(day ?care|child ?care|babysit\w*|after ?school care)\b", "dependent care deduction"),
    (r"\b(car|cars|truck|trucks|auto|automobile)\b", "vehicle"),
    (r"\b(proof|prove|paperwork|papers|documents?)\b", "verification"),
    (r"\b(rent|mortgage|housing|landlord)\b", "shelter costs"),
    (r"\b(lights?|electric\w*|power bill|gas bill|heat\w*|air condition\w*|a/c)\b",
     "utility standard"),
    (r"\b(paychecks?|pay ?stubs?|paycheck stubs?|wages?|salary|job|jobs)\b", "earned income wages"),
    (r"\b(boyfriend|girlfriend|roommates?|live together|lives with|living with)\b",
     "household live together purchase prepare meals"),
    (r"\b(kids?|son|daughter|baby)\b", "child children"),
    (r"\b(college|university|community college)\b", "student higher education"),
    (r"\b(how long|deadline|how many days|how soon|wait)\b", "processing days"),
    (r"\b(turned down|rejected|denied|denial)\b", "denial notice"),
    (r"\b(renew|renewal|renewing)\b", "recertification"),
    (r"\b(senior|seniors|old age|older)\b", "elderly"),
    (r"\b(doctor|medicine|prescriptions?|copays?|hospital|dental)\b", "medical expenses"),
    (r"\b(savings|bank account|checking account|cash on hand)\b", "resources"),
    (r"\b(skip|skipped|missed|miss|no.show)\b", "missed interview"),
    (r"\b(apply|applying|sign up)\b", "application"),
    (r"\b(phone interview|by phone|over the phone)\b", "telephone interview"),
    (r"\b(tips)\b", "earned income"),
    (r"\b(side job|gig|uber|doordash|self.employed|own business)\b", "self-employment income"),
    (r"\b(alimony|child support)\b", "support payments"),
    (r"\b(unemployment)\b", "unemployment compensation unearned income"),
    (r"\b(social security|ssi|disability check)\b", "unearned income benefits"),
    (r"\b(change jobs?|raise|new job|lost (my )?job|hours cut)\b", "report changes"),
    (r"\b(caseworker|worker)\b", "eligibility worker"),
]


def expand(query: str) -> str:
    low = query.lower()
    extra = [rule for pattern, rule in PLAIN_TO_RULE if re.search(pattern, low)]
    return query + (" " + " ".join(extra) if extra else "")
