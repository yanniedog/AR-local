"""Bounded rule measurements per published savings rate. These are review
clues, never account-qualification decisions. Preserve conflicting amounts,
source ordinals and unknowns, without taking any values from sibling tiers.
"""
from __future__ import annotations

import re
from collections import defaultdict

_NUMBERS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_COUNT = r"(?P<count>[0-9]{1,2}|zero|one|two|three|four|five)"
_WITHDRAWAL = r"withdrawals?\b(?!\s+(?:fees?|charges?|limits?|penalties|restrictions?)\b)"
_NO_WITHDRAWALS = re.compile(r"\b(?:(?:no|without(?: any)?|zero|0)\s+" + _WITHDRAWAL
                             + r"|withdrawals? (?:are |is )?(?:prohibited|not (?:allowed|permitted))\b)")
_ALLOWANCES = (
    re.compile(r"\b(?:up to|maximum(?: of)?|no more than) " + _COUNT + r" " + _WITHDRAWAL),
    re.compile(r"\b" + _COUNT + r" " + _WITHDRAWAL
               + r" (?:or (?:less|fewer)|(?:(?:each|per) month )?(?:(?:are|is) )?(?:allowed|permitted))\b"),
)


def withdrawal_limits(text):
    """Ignore general access and fee wording when extracting count clues."""
    limits = {0} if _NO_WITHDRAWALS.search(text) else set()
    for pattern in _ALLOWANCES:
        for match in pattern.finditer(text):
            count = match["count"]
            limits.add(_NUMBERS[count] if count in _NUMBERS else int(count))
    return sorted(limits)


_AMOUNT = r"(?:aud\s*)?\$\s*(\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.(\d{1,2}))?(?![\w%]|[.,]\d|\s*(?:k|m|million)\b)"
_BONUS_CAP = re.compile(
    r"\b(?:bonus interest is only (?:paid up to|applicable for deposit balance up to)|"
    r"applies only on balances up to|bonus interest paid on portion of account balance up to) " + _AMOUNT)
_SHARED = re.compile(r"\b(up to|exceeding) a combined balance of " + _AMOUNT)
_GROWTH = (
    re.compile(r"\bgrow " + _AMOUNT + r" by last business day of month\b"),
    re.compile(r"\bgrow (?:your |their )?(?:(?:total )?(?:save account balances?|savings|account balance|balance|account) by )"
               r"(?:at least |a minimum of )?" + _AMOUNT),
    re.compile(r"\b(?:balance |balances? (?:needs? to |must )?)increase(?:s|d)? "
               r"(?:per month )?(?:of |by )?(?:at least )?" + _AMOUNT),
    re.compile(r"\bincreases? by " + _AMOUNT + r" by the end of each calendar month\b"),
    re.compile(r"\bat least " + _AMOUNT + r" greater than the closing balance\b"),
)
_ACTIVITY = re.compile(
    r"\b(?:(?:make|complete|perform) (?:at least )?|(?<=\+ ))"
    r"([1-9]\d?|one|two|three|four|five)(?: or more)? (?:eligible |qualifying )?"
    r"(?:(?:visa(?: debit)? )?card )?(purchases?|transactions?)\b(?! accounts?\b)")
_CARD = re.compile(r"\b([1-9]\d?) or more (?:eligible )?visa debit card purchases? per month\b")
_WORDS = {word: n for n, word in enumerate("one two three four five".split(), start=1)}
_AGE_OF_FUNDS = re.compile(r"\bbonus rate earned on funds in the account greater than ([1-9]\d{0,2}) days\b")
_NO_REWARD = re.compile(r"\bno bonus interest is earned on balances greater than " + _AMOUNT)
_ONE_ONLY = re.compile(r"\bno more than one \(1\) withdrawal is made during a calendar month\b")
_ANY_GROWTH = re.compile(
    r"\b(?:higher (?:account )?balance at the end of the month|"
    r"grow your savings balance each calendar month|balance [^.]{1,80}higher than the account balance|grow your balance (?:by any amount|every month))\b")
_NO_INTEREST = re.compile(
    r"\b(?:(?:excluding|not including any|this excludes|excl\.|in addition to|on top of any) interest\b|interest payments don['\u2019]t count\b)")
_DEPOSIT = re.compile(r"\b(?:a single|at least one|at least 1) (?:eligible )?deposit\b(?! accounts?\b)")
_NOT_DEPOSIT = re.compile(
    r"\b(?:interest credits do not constitute a deposit|"
    r"make at least one (?:eligible )?deposit\. interest paid into the account doesn['\u2019]t count)(?:\.|$)")
_UNDER_21 = re.compile(r" a month for customers under 21\b(?![.,]\d)")
_FROM_21 = re.compile(r" a month for customers 21 or over\b")
_DURATION = re.compile(
    r"\b(?:(?:bonus |interest )?rate (?:is the total rate payable |[0-9.]+% )?for (?:the )?|"
    r"bonus (?:interest |rate )?for (?:the )?|"
    r"[0-9.]+% will be applied to the account for the |"
    r"you['\u2019]ll also get this for the (?=first four months after opening your first nab isaver account))"
    r"first ([1-9]\d?|one|two|three|four|five) months?\b")
_WITHDRAW_AMOUNT = re.compile(r"\bwithdraw up to " + _AMOUNT + r" per month\b")
_SINGLE = re.compile(r"\b(?:a single|at least one|at least 1) deposit (?:of (?:at least |a minimum of )?)?" + _AMOUNT)
_NONE = re.compile(r"\b(?:don['\u2019]t|do not) make (?:any |a )?withdrawals?\b(?! fees?\b)")
_WITHDRAWALS = re.compile(r"\b([1-9]\d?) or (?:less|fewer) withdrawals? per month\b")
# Deliberately narrow. A monthly external deposit can otherwise be confused
# with an account maximum or a transfer limit in the same sentence.
_SPEND = re.compile(r"^\$2,000 from an external account to your linked spendme transaction account\.?$")


def _cents(match, first=1):
    return int(match[first].replace(",", "")) * 100 + int((match[first + 1] or "").ljust(2, "0"))


def measurements(sources):
    """sources contain the core term or the original deposit condition index."""
    values = defaultdict(dict)

    def keep(kind, n, ref):
        entries = values[kind].setdefault(n, [])
        if ref not in entries:
            entries.append(ref)

    for ref, text in sources:
        if not text:
            continue
        for pattern in _GROWTH:
            for match in pattern.finditer(text):
                age = "growthUnder21Cents" if _UNDER_21.match(text, match.end()) else (
                    "growthFrom21Cents" if _FROM_21.match(text, match.end()) else "growthCents")
                keep(age, _cents(match), ref)
        if (_ANY_GROWTH.search(text) or "is higher than at the first business day of the month" in text):
            keep("growth", 1, ref)
        if _NO_INTEREST.search(text) and re.search(r"\b(?:grow|growth|balance|deposit|deposits|higher|increased?)\b", text):
            keep("interestExcluded", 1, ref)
        for n in withdrawal_limits(text):
            keep("withdrawals", n, ref)
        if _ONE_ONLY.search(text):
            keep("withdrawals", 1, ref)
        if _NONE.search(text):
            keep("withdrawals", 0, ref)
        for match in _WITHDRAWALS.finditer(text):
            keep("withdrawals", int(match[1]), ref)
        for pattern in (_ACTIVITY, _CARD):
            for match in pattern.finditer(text):
                n = match[1]
                keep("activity", _WORDS[n] if n in _WORDS else int(n), ref)
        if _DEPOSIT.search(text):
            keep("deposit", 1, ref)
        if _NOT_DEPOSIT.search(text):
            keep("interestNotDeposit", 1, ref)
        for match in _SINGLE.finditer(text):
            keep("singleCents", _cents(match), ref)
        if _SPEND.fullmatch(text):
            keep("spendMeCents", 200_000, ref)
        for match in _AGE_OF_FUNDS.finditer(text):
            keep("fundsOlderDays", int(match[1]), ref)
        for match in _NO_REWARD.finditer(text):
            keep("noBonusAboveCents", _cents(match), ref)
        if text == "rate calculated if the account doesn't meet bonus rate requirements":
            keep("fallback", 1, ref)
        if "this contribution is paid into the nominated eligible community organisation's community access account" in text:
            keep("community", 1, ref)
        if text.removesuffix(".") == ("if there are any withdrawals between january 1 and october 31 "
                                      "the account will be closed and the bonus forfeited"):
            keep("seasonalForfeit", 1, ref)
        for match in _DURATION.finditer(text):
            n = match[1]
            keep("firstMonths", _WORDS[n] if n in _WORDS else int(n), ref)
        for match in _WITHDRAW_AMOUNT.finditer(text):
            keep("withdrawalCents", _cents(match), ref)
        for match in _BONUS_CAP.finditer(text):
            keep("bonusCapCents", _cents(match), ref)
        for match in _SHARED.finditer(text):
            keep("combinedCapCents" if match[1] == "up to" else "combinedAboveCents", _cents(match, 2), ref)
        if "bonus rates available from time to time for selected customers" in text:
            keep("invitation", 1, ref)
        if "lock saver feature is enabled" in text:
            keep("locked", 1, ref)
        if "provide 32 days' advance notice to unlock" in text:
            keep("noticeDays", 32, ref)
        if "calculated daily on the portion of the balance within each balance bracket" in text:
            keep("tierPortions", 1, ref)
        if "bonus interest is calculated on minimum monthly balance" in text:
            keep("lowestBalance", 1, ref)
        if "the bonus intro rate applies for 4 months starting on the day" in text:
            keep("firstMonths", 4, ref)
        if "linked eligible account within sixty (60) days of membership opening" in text:
            keep("linkedByDays", 60, ref)
        if "on or before the second last banking day" in text:
            keep("penultimateBankingDay", 1, ref)
        if re.search(r"(?<!on or )before the second last banking day", text):
            keep("penultimateBankingDay", 0, ref)
        if "on or before the last business day" in text or "by last business day" in text:
            keep("lastBusinessDay", 1, ref)
        if re.search(r"(?<!on or )before the last business day", text):
            keep("lastBusinessDay", 0, ref)
    return [{"kind": kind, "value": value, "sources": refs}
            for kind, field in sorted(values.items()) for value, refs in sorted(field.items())]
