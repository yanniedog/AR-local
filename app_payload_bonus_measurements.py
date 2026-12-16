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


_WAIVED_BEFORE = re.compile(
    r"\b(?:(?:not required|no need|(?:do not|don['\u2019]t) (?:need|have)) to (?:make )?|"
    r"(?:no need for|without (?:making|requiring)|(?:do not|don['\u2019]t) require) )"
    r"(?:(?:a single|at least one|at least 1) (?:eligible )?)?$")
_WAIVED_AFTER = re.compile(
    r"(?: (?:of )?(?:(?:at least|a minimum of) )?(?:aud )?\$[\d,]+(?:\.\d{1,2})?)?"
    r"(?: (?:each|per|a) (?:calendar )?month)? "
    r"(?:(?:(?:is|are) not|(?:isn|aren)['\u2019]t|no longer) (?:required|necessary|needed|mandatory)|"
    r"(?:(?:is|are) )?(?:optional|waived))\b")
_NO_ACTION_NEEDED = re.compile(r" (?:(?:is|are) )?(?:required|necessary|needed|mandatory)\b")


def waived(match, *, zero=False):
    """Only inspect the immediate predicate. A waiver can sit next to an affirmative rule."""
    text = match.string
    return bool(_WAIVED_BEFORE.search(text, max(0, match.start() - 90), match.start())
                or _WAIVED_AFTER.match(text, match.end())
                or (zero and _NO_ACTION_NEEDED.match(text, match.end())))


def withdrawal_limits(text, *, original=False):
    """Ignore general access and fee wording when extracting count clues."""
    limits = {0 for m in _NO_WITHDRAWALS.finditer(text) if original or not waived(m, zero=True)}
    for pattern in _ALLOWANCES:
        for match in pattern.finditer(text):
            if not original and waived(match):
                continue
            count = match["count"]
            limits.add(_NUMBERS[count] if count in _NUMBERS else int(count))
    return sorted(limits)


_AMOUNT = r"(?:aud\s*)?\$\s*(\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.(\d{1,2}))?(?![\w%]|[.,]\d|\s*(?:k|m|million)\b)"
_BONUS_CAP = re.compile(
    r"\b(?:bonus interest is only (?:paid up to|applicable for deposit balance up to)|"
    r"applies only on balances up to|bonus interest paid on portion of account balance up to) " + _AMOUNT)
_SHARED = re.compile(r"\b(up to|exceeding) a combined balance of " + _AMOUNT)
_GROWTH = (
    # This abbreviated term is published verbatim. Never interpret a bare
    # "grow $X" inside an unrelated product or rewards sentence.
    re.compile(r"^grow " + _AMOUNT + r" by last business day of month\.?$"),
    re.compile(r"\bgrow (?:your |their )?(?:total )?(?:save account balances?|savings|account balance|balance|account) "
               r"by (?:at least |a minimum of )?" + _AMOUNT),
    re.compile(r"\b(?:balance |balances? (?:needs? to |must )?)increase(?:s|d)? "
               r"(?:per month )?(?:of |by )?(?:at least )?" + _AMOUNT),
    re.compile(r"\bbalance of the future saver account increases by " + _AMOUNT + r" by the end of each calendar month\b"),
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
_GROWTH_EXCLUSION = re.compile(
    r"\b(?:grow (?:your|their) (?:total save account balances?|savings(?: balance)?|account balance|balance|account)|"
    r"balance (?:increased|of the future saver account increases)|higher account balance)"
    r"(?:(?!\b(?:deposits?|withdrawals?)\b|[.;](?!\d)).){0,150}?"
    r"(?:excluding|not including any|this excludes|on top of any) interest\b")
_BALANCE_EXCLUSION = re.compile(
    r"\b(?:account|closing) balance(?: on the last day of the month)? \((?:excluding|excl\.) interest\) "
    r"[^.;]{0,100}?\b(?:higher|greater) than\b")
_DEPOSIT = re.compile(r"\b(?:a single|at least one|at least 1) (?:eligible )?deposit\b(?! accounts?\b)")
_NOT_DEPOSIT = re.compile(
    r"\b(?:deposits? \(excluding interest\)|add money to your account \(interest payments don['\u2019]t count\)|"
    r"(?:interest credits do not constitute a deposit|"
    r"interest (?:payments|credits) (?:don['\u2019]t|do not) count as (?:deposits|a deposit))(?=[.,;)]| and |$)|"
    r"(?:deposits? (?:must )?exclude interest|"
    r"make at least one (?:eligible )?deposit\. interest paid into the account doesn['\u2019]t count)(?:\.|$))")
_AGE = r"(?:customers? (?:aged )?)?(under 21|21 or over)\b(?![.,]\d)"
_AGE_BEFORE = re.compile(r"\b" + _AGE + r"[:,]? (?:you |they )?(?:must |need to )?$")
_AGE_AFTER = re.compile(r"(?: (?:a|per|each) (?:calendar )?month)? for " + _AGE)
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


def _growth(text):
    for pattern in _GROWTH:
        for match in pattern.finditer(text):
            if waived(match):
                continue
            before = _AGE_BEFORE.search(text, max(0, match.start() - 72), match.start())
            after = _AGE_AFTER.match(text, match.end())
            if before and after and before[1] != after[1]:
                continue
            qualifier = before or after
            kind = "growthCents"
            if qualifier:
                kind = "growthUnder21Cents" if qualifier[1] == "under 21" else "growthFrom21Cents"
            yield kind, _cents(match)
    if _ANY_GROWTH.search(text) or "is higher than at the first business day of the month" in text:
        yield "growth", 1
    if _GROWTH_EXCLUSION.search(text) or _BALANCE_EXCLUSION.search(text):
        yield "interestExcluded", 1


def _transactions(text):
    for n in withdrawal_limits(text):
        yield "withdrawals", n
    if _ONE_ONLY.search(text):
        yield "withdrawals", 1
    if _NONE.search(text):
        yield "withdrawals", 0
    for match in _WITHDRAWALS.finditer(text):
        yield "withdrawals", int(match[1])
    for pattern in (_ACTIVITY, _CARD):
        for match in pattern.finditer(text):
            if waived(match):
                continue
            n = match[1]
            yield "activity", _WORDS[n] if n in _WORDS else int(n)
    if any(not waived(m) for m in _DEPOSIT.finditer(text)):
        yield "deposit", 1
    if _NOT_DEPOSIT.search(text):
        yield "interestNotDeposit", 1
    for match in _SINGLE.finditer(text):
        if not waived(match):
            yield "singleCents", _cents(match)
    if _SPEND.fullmatch(text):
        yield "spendMeCents", 200_000


def _account_terms(text):
    for match in _AGE_OF_FUNDS.finditer(text):
        yield "fundsOlderDays", int(match[1])
    for match in _NO_REWARD.finditer(text):
        yield "noBonusAboveCents", _cents(match)
    if text == "rate calculated if the account doesn't meet bonus rate requirements":
        yield "fallback", 1
    if "this contribution is paid into the nominated eligible community organisation's community access account" in text:
        yield "community", 1
    if text.removesuffix(".") == ("if there are any withdrawals between january 1 and october 31 "
                                  "the account will be closed and the bonus forfeited"):
        yield "seasonalForfeit", 1
    for match in _DURATION.finditer(text):
        n = match[1]
        yield "firstMonths", _WORDS[n] if n in _WORDS else int(n)
    for match in _WITHDRAW_AMOUNT.finditer(text):
        yield "withdrawalCents", _cents(match)
    for match in _BONUS_CAP.finditer(text):
        yield "bonusCapCents", _cents(match)
    for match in _SHARED.finditer(text):
        yield "combinedCapCents" if match[1] == "up to" else "combinedAboveCents", _cents(match, 2)
    if "bonus rates available from time to time for selected customers" in text:
        yield "invitation", 1
    if "lock saver feature is enabled" in text:
        yield "locked", 1
    if "provide 32 days' advance notice to unlock" in text:
        yield "noticeDays", 32
    if "calculated daily on the portion of the balance within each balance bracket" in text:
        yield "tierPortions", 1
    if "bonus interest is calculated on minimum monthly balance" in text:
        yield "lowestBalance", 1
    if "the bonus intro rate applies for 4 months starting on the day" in text:
        yield "firstMonths", 4
    if "linked eligible account within sixty (60) days of membership opening" in text:
        yield "linkedByDays", 60


def _deadlines(text):
    if "on or before the second last banking day" in text:
        yield "penultimateBankingDay", 1
    if re.search(r"(?<!on or )before the second last banking day", text):
        yield "penultimateBankingDay", 0
    if "on or before the last business day" in text or "by last business day" in text:
        yield "lastBusinessDay", 1
    if re.search(r"(?<!on or )before the last business day", text):
        yield "lastBusinessDay", 0


_STANDARD_ABOVE = re.compile(
    r"bonus interest is paid on balances up to " + _AMOUNT +
    r" with balances in excess of " + _AMOUNT + r" receiving the standard rate\.?")
_SPEND_SAVE = re.compile(r"on up to " + _AMOUNT + r" spend&save variable bonus rate\.?")
_INTRO = re.compile(
    r"introductory bonus margin is only available for a period of ([1-9]\d?) months? "
    r"to customers who have not held a nab isaver in the last ([1-9]\d?) months? "
    r"\(on balances up to \$([1-9]\d{0,2}) million\)\.?")
_FALLBACK = re.compile(
    r"bonus (?:rate|interest) applies if bonus criteria is met\. otherwise only base rate"
    r"(?: \((\d{1,2})(?:\.(\d{1,3}))?%\))? will apply\.?")
_CUSTOMER_AGE = re.compile(
    r"for customers ([1-9]\d?) years old or (older|younger),? subject to eligibility criteria being met\.?")

# Whole statements only. Never let a heading, billing frequency, numerical
# rate or month code establish a qualifying deposit or a reward period.
_STATEMENTS = {
    "interest is calculated daily and paid monthly on your balance at a tiered interest rate":
        ("dailyMonthly", "tiered"),
    "interest rate is variable, calculated daily on whole of balance and credited monthly":
        ("dailyMonthly", "wholeBalance"),
    "calculated daily and paid monthly": ("dailyMonthly",),
    "interest is calculated daily on the closing balance and credited on the last day of each month":
        ("dailyClosing", "paidLastDay"),
    "interest is calculated daily on your account balance up to the second last business day of the month. "
    "interest is paid into the account on the last business day of the month":
        ("calculatedToPenultimate", "paidLastBusinessDay"),
    "rate available to existing customers": ("existingCustomers",),
    "rate available to new customers": ("newCustomers",),
    "rate available for new accounts": ("newAccounts",),
    "to be eligible for bonus interest, the account balance must be zero or in credit": ("nonNegative",),
    "monthly deposit and no-withdrawal bonus": ("deposit", "withdrawals"),
    "bonus rate payable for a calendar month when the eligibility criteria below are met, "
    "in addition to the base rate": ("additionalToBase",),
    "linked mystate bank glide account or basic account": ("glideOrBasic",),
    "bonus interest paid in any month the account balance grows (not including interest credits)":
        ("growth", "interestExcluded"),
}


def _qualifiers(text):
    for kind in _STATEMENTS.get(text.removesuffix("."), ()):
        yield kind, 0 if kind == "withdrawals" else 1
    if match := re.fullmatch(r"applicable on balances up to " + _AMOUNT + r"\.?", text):
        yield "applicableUpToCents", _cents(match)
    if match := re.fullmatch(r"applicable on the portion of the balance over " + _AMOUNT + r"\.?", text):
        yield "portionAboveCents", _cents(match)
    if match := re.fullmatch(r"bonus promotional ([1-9]\d?) month rate on new accounts up to " + _AMOUNT + r"\.?", text):
        yield "introMonths", int(match[1])
        yield "newAccounts", 1
        yield "bonusCapCents", _cents(match, 2)
    if match := re.fullmatch(r"(\d{1,2})\.(\d{1,3})% interest is applied to the entirety of the balance "
                             r"regardless of whether or not the bonus criteria is met\.", text):
        yield "unconditionalMilliPercent", int(match[1]) * 1000 + int(match[2].ljust(3, "0"))
        yield "wholeBalance", 1
    if text == ("for reward saver kick start accounts opened prior to 1 september 2021, the fixed bonus "
                "interest rate continues to apply. can be converted to the kick start bonus interest rate on request. "
                "the fixed bonus interest rate is payable on balances from $0-$4999 at 1.00% p.a. "
                "bonus interest criteria applies."):
        yield "openedBefore", 20210901
        yield "bonusCapCents", 499900
        yield "fixedBonusMilliPercent", 1000
    if match := _STANDARD_ABOVE.fullmatch(text):
        if _cents(match) == _cents(match, 3):
            yield "bonusCapCents", _cents(match)
            yield "standardAbove", 1
    if match := _SPEND_SAVE.fullmatch(text):
        yield "bonusCapCents", _cents(match)
    if match := _INTRO.fullmatch(text):
        yield "introMonths", int(match[1])
        yield "priorHoldingMonths", int(match[2])
        yield "bonusCapCents", int(match[3]) * 100_000_000
    if match := _FALLBACK.fullmatch(text):
        if match[1] is None:
            yield "baseOtherwise", 1
        else:
            yield "baseMilliPercent", int(match[1]) * 1000 + int((match[2] or "").ljust(3, "0"))
    if match := _CUSTOMER_AGE.fullmatch(text):
        yield "minAge" if match[2] == "older" else "maxAge", int(match[1])
    if (text.startswith("to earn bonus interest rates, grow your account by at least ") and
            text.endswith("and keep your balance above $0.")):
        yield "positiveBalance", 1
    if (text.startswith("bonus interest earned for each month ") and
            re.search(r"\band the account has a credit balance at all times during (?:the|that) month\.?$", text)):
        yield "creditThroughout", 1
    if text.endswith("if an account is closed, no bonus interest will be payable for the month of closure."):
        yield "closureForfeit", 1
    if "if these conditions are met: no withdrawals or transfers are made in the month, account not closed during the month and " in text:
        yield "closureForfeit", 1
        yield "noTransfers", 1
    if re.search(r"if bonus interest criteria are not met for the calendar month, both the standard variable "
                 r"bonus interest and (?:introductory )?fixed bonus interest rate are forfeited\.?$", text):
        yield "loseBoth", 1
    if text.startswith("bonus interest is paid on each portion of your balance within each strata (tier)."):
        yield "tierPortions", 1
    if re.fullmatch(r"customer must grow their total save account balances by at least " + _AMOUNT +
                    r" each month, excluding interest credits\. does not include accounts that are linked "
                    r"as offsets at the end of the month\.", text):
        yield "combinedGrowth", 1
        yield "excludeOffsets", 1
    if text.startswith("open an account online and earning an extra online bonus rate for the first ") and (
            ". new maxi saver customers only." in text):
        yield "onlineOpening", 1
        yield "newToProduct", 1


def measurements(sources):
    """Sources contain the core term or the original deposit condition index."""
    values = defaultdict(dict)
    for ref, text in sources:
        if not text:
            continue
        for extract in (_growth, _transactions, _account_terms, _deadlines, _qualifiers):
            for kind, value in extract(text):
                refs = values[kind].setdefault(value, [])
                if ref not in refs:
                    refs.append(ref)
    return [{"kind": kind, "value": value, "sources": refs}
            for kind, field in sorted(values.items()) for value, refs in sorted(field.items())]
