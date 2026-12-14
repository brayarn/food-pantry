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

from app.search import NEEDS, WEEKDAYS, Match, SearchResult, Slot, fmt_time, is_weekly

log = logging.getLogger("app.llm")

MAX_PANTRIES_IN_PROMPT = 3  # keeps the prompt short enough for a very small model

SYSTEM_PROMPT = (
    "You write short referral notes for food pantry clients. Use only the facts "
    "given. Write the note in the same style as the example: plain sentences to "
    "the client, no greeting, no sign-off, and nothing that is not in the facts."
)

INSTRUCTION = "Write the referral note."

# One worked example (prompt v3). Small models copy an example's format far
# more reliably than they follow written rules: with rules alone, Qwen2.5-0.5B
# wrote letters with [Client's Name] placeholders and invented dialogues. The
# pantries here are made up; check_output flags a note that copies them.
EXAMPLE_NAMES = ("Example Pantry", "Sample Food Closet")
EXAMPLE_NOTE = (
    "Go to Example Pantry at 100 Example Ave, Springfield. It is open from "
    "9:00 AM to 11:00 AM on the first Saturday of the month, so the next dates "
    "are Saturday, January 2 and Saturday, February 6. No appointment is "
    "needed, but bring a photo ID. If you cannot wait until then, Sample Food "
    "Closet at 200 Sample St is open every Saturday from 10:00 AM to 12:00 PM, "
    "but you need an appointment: call (555) 010-0198."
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


def describe(match: Match, needs: tuple[str, ...] = ()) -> str:
    """One pantry as a single line of facts for the prompt.

    How food is handed out and what kind it is are added only when the
    volunteer chose client needs, so prompts without needs stay exactly as
    measured in the model comparison.
    """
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
        if needs and slot.service_model:
            parts.append(f"Pickup: {slot.service_model}.")
        if needs and slot.food_format:
            parts.append(f"Food: {slot.food_format}.")
    return " ".join(parts)


def _request(window: str, area: str, matches: list[Match], needs: tuple[str, ...] = ()) -> str:
    facts = "\n".join(f"{i}. {describe(m, needs)}" for i, m in enumerate(matches, start=1))
    needed = f" The client needs: {', '.join(NEEDS[n][1] for n in needs).lower()}." if needs else ""
    return (
        f"The client can pick up food on {window}, near {area}.{needed}\n\n"
        f"Pantries open then, closest first:\n{facts}\n\n{INSTRUCTION}"
    )


def _example_request() -> str:
    def slot(start, end, frequency, upcoming, appointment, requirements):
        return Slot(weekday=5, start_min=start, end_min=end, frequency=frequency,
                    appointment_only=appointment, residents_only=None,
                    requirements=requirements, notes=None, food_format=None,
                    service_model=None, upcoming=upcoming)

    example = [
        Match("EX-1", EXAMPLE_NAMES[0], "100 Example Ave", "Springfield", "MD", "20000",
              "(555) 010-0199", 0.4,
              [slot(540, 660, "1st of the Month", ["2027-01-02", "2027-02-06"], False, "Photo ID")]),
        Match("EX-2", EXAMPLE_NAMES[1], "200 Sample St", "Springfield", "MD", "20000",
              "(555) 010-0198", 1.1,
              [slot(600, 720, "Every Week", ["2026-12-19", "2026-12-26"], True, None)]),
    ]
    return _request("Saturday 9:00 AM to 12:00 PM", "20000", example)


def build_messages(result: SearchResult) -> list[dict]:
    """System rules, one worked example, then the real request."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _example_request()},
        {"role": "assistant", "content": EXAMPLE_NOTE},
        {"role": "user", "content": _request(
            result.window, result.area, result.matches[:MAX_PANTRIES_IN_PROMPT], result.needs)},
    ]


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


def _names(name: str, lowered_text: str) -> bool:
    """Whether the text names this pantry, with or without a leading "The"."""
    name = name.lower()
    return name.removeprefix("the ") in lowered_text


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)[-10:]


def check_output(text: str, result: SearchResult) -> list[str]:
    """Problems with the model's text, compared to the facts it was given."""
    if not text.strip():
        return ["The model returned no text."]
    # Curly apostrophes and markdown bold would hide "don't" and pantry names.
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("*", "")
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
    if not any(_names(m.name, lowered) for m in shown):
        problems.append("The note does not name any of the listed pantries.")

    if any(name.lower() in lowered for name in EXAMPLE_NAMES):
        problems.append("Copies the worked example instead of the real pantries.")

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
        # A pantry named in the sentence pins it further: the claim must be
        # true of that pantry, not just of some pantry on the list.
        times = {t for t in (_minutes(m) for m in _TIME_RE.finditer(sentence)) if t is not None}
        named = [m for m in shown if _names(m.name, sentence.lower())]
        candidates = [s for m in named for s in m.slots] if named else slots
        for m in _EVERY_DAY_RE.finditer(sentence):
            day_name = (m.group(1) or m.group(2)).capitalize()
            weekday = WEEKDAYS.index(day_name)
            weekly = [s for s in candidates if s.weekday == weekday and is_weekly(s.frequency)]
            if len(times) >= 2:  # "from 10:00 AM to 1:00 PM": both must be that slot's
                weekly = [s for s in weekly if {s.start_min, s.end_min} <= times]
            elif times:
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
    return list(dict.fromkeys(problems))  # each distinct problem once
