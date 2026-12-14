"""Ask the private vLLM server to write a referral note, then check what it wrote.

vLLM serves an OpenAI-compatible API, so the app uses the OpenAI client with
`base_url` pointed at the model server's private address (Lecture 14). The
prompt carries only the facts found in the database, and `check_output` flags
any phone number or time in the reply that those facts do not contain.
"""

import logging
import re
import time
from dataclasses import dataclass
from datetime import date

from app.search import WEEKDAYS, Match, SearchResult, fmt_time, is_weekly

log = logging.getLogger("app.llm")

MAX_PANTRIES_IN_PROMPT = 3  # keeps the prompt short enough for a very small model

SYSTEM_PROMPT = (
    "You write short referral notes that a food pantry volunteer reads to a "
    "client or hands to them. Use ONLY the facts given. Never add distances, "
    "items to bring, appointment rules, or schedules that are not in the facts, "
    "and never invent names, addresses, phone numbers, dates, or times. Write "
    "directly to the client in plain sentences. Do not write a letter: no "
    "greeting, no sign-off, and no placeholders in square brackets."
)


class ModelUnavailable(Exception):
    """The model server could not be reached or returned an error."""


@dataclass
class Generation:
    text: str
    model: str
    latency_ms: int
    completion_tokens: int | None
    # "stop" if the model finished on its own, "length" if max_tokens cut it off
    finish_reason: str | None = None


def describe(match: Match) -> str:
    """One pantry as a single line of facts for the prompt."""
    parts = [f"{match.name}, {match.full_address}."]
    if match.phone:
        parts.append(f"Phone {match.phone}.")
    for slot in match.slots:
        parts.append(f"Open {slot.when}.")
        if slot.upcoming:
            dates = [date.fromisoformat(d) for d in slot.upcoming]
            parts.append(f"Next open dates: {' and '.join(f'{d:%A}, {d:%B} {d.day}' for d in dates)}.")
        parts.append("Appointment required." if slot.appointment_only else "No appointment needed.")
        if slot.requirements:
            parts.append(f"Bring: {slot.requirements}.")
        if slot.residents_only:
            parts.append(f"Residents only: {slot.residents_only}.")
    return " ".join(parts)


def build_messages(result: SearchResult) -> list[dict]:
    facts = "\n".join(
        f"{i}. {describe(m)}"
        for i, m in enumerate(result.matches[:MAX_PANTRIES_IN_PROMPT], start=1)
    )
    user = (
        f"The client can pick up food on {result.window}, near {result.area}.\n\n"
        f"Pantries open then, closest first:\n{facts}\n\n"
        "Write 3 to 5 short sentences to the client. Name the first pantry exactly "
        "as written above, say when to go using its next open dates, say whether an "
        "appointment is needed, and say what to bring only if the facts list it."
    )
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


class VLLMWriter:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float, max_tokens: int):
        from openai import OpenAI

        self.model = model
        self.max_tokens = max_tokens
        # vLLM checks the key only if it was started with --api-key; the client
        # still needs a non-empty value.
        self.client = OpenAI(
            base_url=base_url, api_key=api_key or "EMPTY", timeout=timeout, max_retries=0
        )

    def write(self, messages: list[dict]) -> Generation:
        from openai import OpenAIError

        started = time.perf_counter()
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=self.max_tokens,
                temperature=0.2,
            )
        except OpenAIError as exc:
            log.warning("vLLM request failed: %s", exc)
            raise ModelUnavailable(str(exc)) from exc
        latency_ms = round((time.perf_counter() - started) * 1000)
        tokens = response.usage.completion_tokens if response.usage else None
        choice = response.choices[0]
        log.info(
            "vLLM reply in %d ms, %s completion tokens, finish_reason=%s",
            latency_ms, tokens, choice.finish_reason,
        )
        text = (choice.message.content or "").strip()
        return Generation(text=text, model=response.model or self.model,
                          latency_ms=latency_ms, completion_tokens=tokens,
                          finish_reason=choice.finish_reason)


_PHONE_RE = re.compile(r"\(?\b(\d{3})\)?[\s.-]*(\d{3})[\s.-]*(\d{4})\b")
_PROMPT_PHRASES = (
    "the client can pick up food on",
    "pantries open then, closest first",
    "next open dates:",
    "next dates:",
)
_DAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_PLACEHOLDER_RE = re.compile(r"\[[^\[\]\n]{1,40}\]")
_EVERY_DAY_RE = re.compile(rf"\b(?:every|each)\s+({_DAYS})\b|\b({_DAYS})s\b", re.IGNORECASE)
_WEEKLY_RE = re.compile(r"\b(?:every week|each week|(?<!bi-)(?<!bi)weekly)\b", re.IGNORECASE)
_NEGATION_RE = re.compile(
    r"\b(?:no|not|don't|do not|doesn't|does not|without|isn't|is not|never)\b", re.IGNORECASE
)
_TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\b\.?", re.IGNORECASE)


def _minutes(m: re.Match) -> int | None:
    """A _TIME_RE match as minutes after midnight, or None if it is not a real time."""
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if not (1 <= hour <= 12 and minute < 60):
        return None
    return (hour % 12 + (12 if m.group(3).lower() == "p" else 0)) * 60 + minute


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)[-10:]


def check_output(text: str, result: SearchResult) -> list[str]:
    """Problems with the model's text, compared to the facts it was given."""
    if not text.strip():
        return ["The model returned no text."]
    shown = result.matches[:MAX_PANTRIES_IN_PROMPT]
    problems = []

    known_phones = {_digits(m.phone) for m in shown if m.phone}
    for m in _PHONE_RE.finditer(text):
        if "".join(m.groups()) not in known_phones:
            problems.append(f"Phone number {m.group(0).strip()} is not in the directory.")

    known_times = {result.start_min, result.end_min}
    for match in shown:
        for slot in match.slots:
            known_times.update({slot.start_min, slot.end_min})
    for m in _TIME_RE.finditer(text):
        minutes = _minutes(m)
        if minutes is None:
            continue
        if minutes not in known_times:
            problems.append(f"Time {fmt_time(minutes)} does not match any listed hours.")

    lowered = text.lower()
    if not any(m.name.lower() in lowered for m in shown):
        problems.append("The note does not name any of the listed pantries.")

    # Phrases that only appear in the prompt: the model copied it back.
    if any(phrase in lowered for phrase in _PROMPT_PHRASES):
        problems.append("Repeats the prompt's fact list instead of writing a note.")

    for placeholder in dict.fromkeys(_PLACEHOLDER_RE.findall(text)):
        problems.append(f"Contains a placeholder: {placeholder}")

    slots = [slot for match in shown for slot in match.slots]
    sentences = re.split(r"(?<=[.!?])\s+", text)
    for sentence in sentences:
        # Times in the same sentence pin the claim to a slot: "10:00 AM to
        # 1:00 PM every Wednesday" must match a weekly Wednesday 10-1 slot.
        times = {t for t in (_minutes(m) for m in _TIME_RE.finditer(sentence)) if t is not None}
        for m in _EVERY_DAY_RE.finditer(sentence):
            day_name = (m.group(1) or m.group(2)).capitalize()
            weekday = WEEKDAYS.index(day_name)
            weekly = [s for s in slots if s.weekday == weekday and is_weekly(s.frequency)]
            if times:
                weekly = [s for s in weekly if {s.start_min, s.end_min} & times]
            if not weekly:
                problems.append(
                    f"Says every {day_name}, but the listed hours are not every {day_name}."
                )
    if _WEEKLY_RE.search(text) and not any(is_weekly(s.frequency) for s in slots):
        problems.append("Says weekly, but none of the listed pantries is open every week.")

    if not any(s.appointment_only for s in slots):
        for sentence in sentences:
            if "appointment" in sentence.lower() and not _NEGATION_RE.search(sentence):
                problems.append(
                    "Mentions an appointment, but none of the listed pantries requires one."
                )
                break
    return problems
