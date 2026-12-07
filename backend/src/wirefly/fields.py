"""Author-facing `Field` for node configuration: `check=`, `regex=` and `hint=`.

A node says in its `Config` class what a field accepts. One declaration gives three things:
the JSON schema (`pattern`, `x-check`, `x-regex`, `x-hint`), a Python check run on every
validation (`re.fullmatch`, ASCII and dot-all), and the rules the browser rebuilds from the
schema. `tests/fixtures/field_checks.json` holds the cases both sides must agree on.

This module must not import `wirefly.node`, which imports `Field` from here.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict

from pydantic import AfterValidator, ValidationError
from pydantic import Field as PydanticField
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

if TYPE_CHECKING:
    from pydantic import BaseModel

    from .node import Node

# Every user-facing string of the field rules. The editor's texts live in
# frontend/src/lib/editor/fieldtexts.ts.
TEXTS: dict[str, str] = {
    "check.lowercase": "lowercase letters only",
    "check.uppercase": "capital letters only",
    "check.letters": "letters only",
    "check.digits": "digits only",
    "check.alphanumeric": "letters and digits only",
    "check.slug": "lowercase letters, digits and dashes (my-name-2)",
    "check.identifier": "a name: letters, digits, _ — not starting with a digit",
    "check.ipv4": "an IPv4 address (192.168.1.10)",
    "check.hostname": "a host name or IPv4 address",
    "check.required": "required",
    "hint.joiner": "; ",
    "regex.default": "does not match the expected format",
    "rule.unknown": "unknown check {name!r}; the checks are: {known}",
    "rule.check_type": "check= takes a check name or a list of check names, not {value!r}",
    "rule.extra_type": "json_schema_extra must be a dict or a callable, not {value!r}",
    "rule.pattern_kwarg":"pattern= is not allowed: use regex= with a portable regular expression",
    "rule.regex_invalid": "regex {regex!r} does not compile: {error}",
    "rule.regex_refused": "regex {regex!r} is not portable: {problem}",
    "rule.not_str": "{owner}: field {field!r} has check= or regex=, which need a str field, not {annotation}",
    "portable.named": "named groups (?P<name>…) and (?P=name) are not portable: use a plain group (…) and repeat the pattern",
    "portable.start": "\\A is not portable: use ^ instead",
    "portable.end": "\\Z is not portable: use $ instead",
    "portable.space": "\\s is not portable: use [ \\t] or the character class you need",
    "portable.nonspace": "\\S is not portable: use [^ \\t] or the character class you need",
    "portable.absolute_end": "\\z is not portable: use $ instead",
    "portable.bigu": "\\U is not portable: write the character out",
    "portable.named_char": "\\N{…} is not portable: write the character out",
    "portable.bracket": "a ] first in a class is not portable: write \\] instead",
    "portable.flags": "inline flags such as (?i) are not portable: write the characters out, for example [aA]",
    "portable.lookbehind": "lookbehind (?<=…) and (?<!…) are not portable: restructure the pattern without it",
    "portable.backref": "back-references such as \\1 are not portable: repeat the pattern instead",
    "portable.quantifier": "{,n} is not portable: write {0,n}",
    "portable.comment": "(?#…) comments are not portable: remove them",
    "portable.atomic": "atomic groups (?>…) are not portable: use a plain group (…)",
    "portable.conditional": "conditionals (?(…)…) are not portable: write out the alternatives",
    "portable.possessive": "possessive quantifiers such as a++ are not portable: use the plain one, such as a+",
    "portable.posix": "POSIX classes such as [[:alpha:]] are not portable: write the characters out, for example [A-Za-z]",
    "error.ge": "must be at least {ge}",
    "error.le": "must be at most {le}",
    "error.gt": "must be more than {gt}",
    "error.lt": "must be less than {lt}",
    "error.whole": "must be a whole number",
    "error.number": "must be a number",
    "error.min_length": "at least {min_length} characters",
    "error.max_length": "at most {max_length} characters",
    "error.choices": "must be one of: {choices}",
}


class FieldRuleError(ValueError):
    """A field declares a rule that cannot work: unknown check, bad or non-portable regex, wrong type."""


# Regex dialect: ASCII classes and dot-all, the same on the server (re) and in the browser (no `u`).
_RE_FLAGS = re.ASCII | re.DOTALL

_OCTET = r"25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9]"
_IPV4 = rf"(?:{_OCTET})(?:\.(?:{_OCTET})){{3}}"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = rf"(?!.{{254}})(?:{_LABEL}(?:\.{_LABEL})*|{_IPV4})"

# name -> (pattern body, hint generated for the field's help and error messages)
CHECKS: dict[str, tuple[str, str]] = {
    "lowercase": (r"[a-z]+", TEXTS["check.lowercase"]),
    "uppercase": (r"[A-Z]+", TEXTS["check.uppercase"]),
    "letters": (r"[A-Za-z]+", TEXTS["check.letters"]),
    "digits": (r"[0-9]+", TEXTS["check.digits"]),
    "alphanumeric": (r"[A-Za-z0-9]+", TEXTS["check.alphanumeric"]),
    "slug": (r"[a-z0-9]+(?:-[a-z0-9]+)*", TEXTS["check.slug"]),
    "identifier": (r"[A-Za-z_][A-Za-z0-9_]*", TEXTS["check.identifier"]),
    "ipv4": (_IPV4, TEXTS["check.ipv4"]),
    "hostname": (_HOSTNAME, TEXTS["check.hostname"]),
    "required": (r"[\d\D]+", TEXTS["check.required"]),
}

_FLAG_GROUP = re.compile(r"\(\?[aiLmsux-]+[:)]")
_POSIX_CLASS = re.compile(r"\[:\^?[a-z]+:\]")  # [:alpha:] inside a bracket expression


def _group_problem(regex: str, i: int) -> str | None:
    """Problem with the `(?...` construct starting at `regex[i]`, if any."""
    if regex.startswith("(?P", i):
        return TEXTS["portable.named"]
    if regex.startswith(("(?<=", "(?<!"), i):
        return TEXTS["portable.lookbehind"]
    if regex.startswith("(?#", i):
        return TEXTS["portable.comment"]
    if regex.startswith("(?>", i):
        return TEXTS["portable.atomic"]
    if regex.startswith("(?(", i):
        return TEXTS["portable.conditional"]
    if _FLAG_GROUP.match(regex, i):
        return TEXTS["portable.flags"]
    return None


def portability_problem(regex: str) -> str | None:
    """Why `regex` would not mean the same in Python and in JavaScript, or None when it is portable."""
    in_class = False
    i = 0
    while i < len(regex):
        c = regex[i]
        if c == "\\":
            nxt = regex[i + 1 : i + 2]
            if nxt == "A":
                return TEXTS["portable.start"]
            if nxt == "Z":
                return TEXTS["portable.end"]
            if nxt == "z":
                return TEXTS["portable.absolute_end"]
            if nxt == "U":
                return TEXTS["portable.bigu"]
            if nxt == "N":
                return TEXTS["portable.named_char"]
            if nxt in ("s", "S"):
                return TEXTS["portable.space"] if nxt == "s" else TEXTS["portable.nonspace"]
            if nxt and nxt in "123456789":
                return TEXTS["portable.backref"]
            i += 2
            continue
        if in_class:
            if c == "[" and _POSIX_CLASS.match(regex, i):
                return TEXTS["portable.posix"]
            in_class = c != "]"
        elif c == "[":
            in_class = True
            i += 1
            if regex[i : i + 1] == "^":
                i += 1
            if regex[i : i + 1] == "]":  # a literal in Python, an empty class in JavaScript
                return TEXTS["portable.bracket"]
            continue
        elif c == "(" and regex.startswith("(?", i):
            problem = _group_problem(regex, i)
            if problem is not None:
                return problem
        elif c == "{" and regex.startswith("{,", i):
            return TEXTS["portable.quantifier"]
        elif c in "*+?}" and regex[i + 1 : i + 2] == "+":
            return TEXTS["portable.possessive"]
        i += 1
    return None


@dataclass(frozen=True)
class _Rule:
    body: str
    message: str  # the error shown when this rule fails
    required: bool = False


class _RuleValidator:
    """The Python check of a field. Each rule must fullmatch; "" is exempt except for `required`."""

    def __init__(self, rules: Sequence[_Rule]) -> None:
        self.rules = tuple(rules)
        self._compiled = tuple(re.compile(r.body, _RE_FLAGS) for r in self.rules)

    def __call__(self, value: str) -> str:
        for rule, compiled in zip(self.rules, self._compiled, strict=True):
            if value == "" and not rule.required:
                continue
            if compiled.fullmatch(value) is None:
                raise ValueError(rule.message)
        return value


def _regex_body(regex: str) -> str:
    problem = portability_problem(regex)
    if problem is not None:
        raise FieldRuleError(TEXTS["rule.regex_refused"].format(regex=regex, problem=problem))
    try:
        re.compile(regex, _RE_FLAGS)
    except re.error as exc:
        raise FieldRuleError(TEXTS["rule.regex_invalid"].format(regex=regex, error=exc)) from None
    return regex


def _check_names(check: str | Sequence[str] | None) -> tuple[str, ...]:
    if check is None:
        return ()
    if isinstance(check, str):
        names: tuple[str, ...] = (check,)
    elif isinstance(check, (list, tuple)) and all(isinstance(n, str) for n in check):
        names = tuple(check)
    else:
        raise FieldRuleError(TEXTS["rule.check_type"].format(value=check))
    for name in names:
        if name not in CHECKS:
            raise FieldRuleError(TEXTS["rule.unknown"].format(name=name, known=", ".join(CHECKS)))
    return tuple(dict.fromkeys(names))  # without repeats, order kept


def _schema_pattern(rule: _Rule) -> str:
    # "" is allowed by every rule but `required`, so the schema allows it too
    return f"^(?:{rule.body})$" if rule.required else f"^(?:{rule.body})?$"


def _merge_extra(user: Any, extra: dict[str, Any]) -> Any:
    if user is None:
        return dict(extra)
    if isinstance(user, dict):
        return {**user, **extra}
    if not callable(user):
        raise FieldRuleError(TEXTS["rule.extra_type"].format(value=user))

    def merged(schema: dict[str, Any]) -> None:
        user(schema)
        schema.update(extra)

    return merged


def Field(  # noqa: N802 - a drop-in for pydantic.Field, same name
    default: Any = PydanticUndefined,
    *,
    check: str | Sequence[str] | None = None,
    regex: str | None = None,
    hint: str | None = None,
    **pydantic_kwargs: Any,
) -> FieldInfo:
    """`pydantic.Field` plus the rules of a str field.

    check: a shortcut name (see `CHECKS`) or a list of them, all of which must hold.
    regex: a regular expression the whole value must match (portable subset only).
    hint: help shown under the field; with `regex`, also the error message when it fails.
    """
    if "pattern" in pydantic_kwargs:
        raise FieldRuleError(TEXTS["rule.pattern_kwarg"])
    names = _check_names(check)
    rules = [_Rule(CHECKS[n][0], CHECKS[n][1], required=n == "required") for n in names]
    if regex is not None:
        rules.append(_Rule(_regex_body(regex), hint if hint is not None else TEXTS["regex.default"]))

    patterns = [_schema_pattern(r) for r in rules]
    extra: dict[str, Any] = {}
    if len(patterns) == 1:
        extra["pattern"] = patterns[0]
    elif patterns:
        extra["allOf"] = [{"pattern": p} for p in patterns]
    if names:
        extra["x-check"] = list(names)
    if regex is not None:
        extra["x-regex"] = regex
    shown_hint = hint if hint is not None else (TEXTS["hint.joiner"].join(CHECKS[n][1] for n in names) or None)
    if shown_hint is not None:
        extra["x-hint"] = shown_hint
    if extra:
        pydantic_kwargs["json_schema_extra"] = _merge_extra(pydantic_kwargs.get("json_schema_extra"), extra)

    info = PydanticField(default, **pydantic_kwargs)
    if rules:
        info.metadata.append(AfterValidator(_RuleValidator(rules)))
    return info


def _has_rules(info: FieldInfo) -> bool:
    return any(isinstance(m, AfterValidator) and isinstance(m.func, _RuleValidator) for m in info.metadata)


def check_rule_fields(model: type[BaseModel]) -> None:
    """Refuse `check=` and `regex=` on a field that is not a str. Runs when the Config class is defined."""
    for name, info in model.model_fields.items():
        if _has_rules(info) and info.annotation is not str:
            annotation = getattr(info.annotation, "__name__", None) or repr(info.annotation)
            raise FieldRuleError(
                TEXTS["rule.not_str"].format(owner=model.__qualname__, field=name, annotation=annotation)
            )


class FieldError(TypedDict):
    """One problem with a node's config. `field` is the dotted location, "" for the node as a whole."""

    field: str
    message: str


# pydantic error type -> the TEXTS key of its message, formatted with the error's ctx
_CTX_TEXTS: dict[str, str] = {
    "greater_than_equal": "error.ge",
    "less_than_equal": "error.le",
    "greater_than": "error.gt",
    "less_than": "error.lt",
    "int_from_float": "error.whole",
    "int_parsing": "error.whole",
    "float_parsing": "error.number",
    "string_too_short": "error.min_length",
    "string_too_long": "error.max_length",
}


def _choices(expected: str) -> str:
    """pydantic's list of choices, "'a', 'b' or 'c'", as "a, b, c"."""
    return ", ".join(item.strip("'\"") for item in re.split(r", | or ", expected))


def _readable(error: dict[str, Any]) -> str:
    kind = error["type"]
    ctx = error.get("ctx") or {}
    if kind == "value_error":  # a validator's own message, without pydantic's "Value error, " prefix
        return str(ctx.get("error", error["msg"].removeprefix("Value error, ")))
    if kind in ("literal_error", "enum"):
        return TEXTS["error.choices"].format(choices=_choices(ctx["expected"]))
    if kind in _CTX_TEXTS:
        return TEXTS[_CTX_TEXTS[kind]].format(**ctx)
    return str(error["msg"])


def _has_placeholder(value: Any) -> bool:
    return isinstance(value, str) and "${" in value


def validate_config(cls: type[Node], config: dict[str, Any], *, skip_placeholders: bool = False) -> list[FieldError]:
    """Every problem with `config` for the node class `cls`, in pydantic's order.

    skip_placeholders: drop the errors of a field whose value is a str containing `${`, since its
    value is only known once expanded (deploy checks the expanded value). An error for the node as
    a whole (model validator, field "") is dropped too when any top-level str value has `${`, since
    it may depend on that value.
    A validator raising something other than a ValueError gives one error for the node as a whole.
    """
    from .node import NODE_FAILURES  # node.py imports Field from this module

    try:
        cls.Config.model_validate(config)
    except ValidationError as exc:
        errors: list[FieldError] = []
        any_placeholder = skip_placeholders and any(_has_placeholder(v) for v in config.values())
        for error in exc.errors():
            loc = error["loc"]
            if skip_placeholders and (_has_placeholder(config.get(loc[0])) if loc else any_placeholder):
                continue
            errors.append(FieldError(field=".".join(str(part) for part in loc), message=_readable(error)))
        return errors
    except NODE_FAILURES as exc:  # a project node's validator with a bug
        return [FieldError(field="", message=f"{type(exc).__name__}: {exc}")]
    return []


__all__ = [
    "CHECKS",
    "TEXTS",
    "Field",
    "FieldError",
    "FieldRuleError",
    "check_rule_fields",
    "portability_problem",
    "validate_config",
]
