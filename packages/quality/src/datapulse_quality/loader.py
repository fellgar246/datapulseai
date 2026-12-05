"""Load YAML quality rules with source locations on validation errors."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast, override

from pydantic import ValidationError
from yaml import SafeLoader, YAMLError
from yaml.constructor import ConstructorError
from yaml.error import MarkedYAMLError
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.reader import ReaderError

from datapulse_core.errors import InvalidInputError
from datapulse_quality.schema import RuleSet

type SourceLocation = tuple[Path, int]


class _RuleLoader(SafeLoader):
    @override
    def construct_mapping(self, node: Node, deep: bool = False) -> dict[Any, Any]:
        if not isinstance(node, MappingNode):
            raise ConstructorError(None, None, "expected a mapping", node.start_mark)
        keys: set[str] = set()
        for key, _ in node.value:
            if isinstance(key, ScalarNode):
                if key.value in keys:
                    raise ConstructorError(
                        None, None, f"duplicate key {key.value!r}", key.start_mark
                    )
                keys.add(key.value)
        return super().construct_mapping(node, deep=deep)

    @override
    def construct_object(self, node: Node, deep: bool = False) -> object:
        try:
            return cast(
                object,
                super().construct_object(node, deep=deep),  # pyright: ignore[reportUnknownMemberType]
            )
        except (ValueError, OverflowError) as exc:
            raise ConstructorError(None, None, str(exc), node.start_mark) from exc


def load_rule_file(path: str | Path) -> RuleSet:
    """Read one YAML document and reject repeated rule IDs within it."""
    return _load(Path(path), {})


def load_rules(directory: str | Path = "rules") -> list[RuleSet]:
    """Read `*.yaml` in path order and require globally unique rule IDs."""
    seen: dict[str, SourceLocation] = {}
    return [_load(path, seen) for path in sorted(Path(directory).glob("*.yaml"))]


def _load(path: Path, seen: dict[str, SourceLocation]) -> RuleSet:
    data, node = _read(path)
    try:
        rule_set = RuleSet.model_validate(data)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        loc = error["loc"]
        if loc[:1] == ("rules",) and len(loc) > 2:
            # The discriminated union inserts the rule type between the index and the field.
            loc = (*loc[:2], *loc[3:])
        if error["type"].startswith("union_tag_"):
            loc = (*loc, "type")
        field = ".".join(map(str, loc))
        reason = error["msg"].removeprefix("Value error, ")
        raise _invalid(path, _line_for(node, loc), reason, field=field) from None

    for index, rule in enumerate(rule_set.rules):
        location = (path, _line_for(node, ("rules", index, "id")))
        if earlier := seen.get(rule.id):
            first_path, first_line = earlier
            reason = f"duplicate rule ID {rule.id!r} (first declared at {first_path}:{first_line})"
            raise _invalid(*location, reason, field=f"rules.{index}.id")
        seen[rule.id] = location
    return rule_set


def _read(path: Path) -> tuple[object, Node]:
    try:
        source = path.read_bytes().decode("utf-8")
    except OSError as exc:
        raise _invalid(path, 1, f"cannot read the file: {exc.strerror}") from None
    except UnicodeDecodeError as exc:
        line = exc.object.count(b"\n", 0, exc.start) + 1
        raise _invalid(path, line, "file must be valid UTF-8") from None

    try:
        loader = _RuleLoader(source)
        try:
            node = loader.get_single_node()
            if node is None:
                raise _invalid(path, 1, "expected a YAML document")
            data = cast(object, loader.construct_document(node))  # pyright: ignore[reportUnknownMemberType]
            return data, node
        finally:
            loader.dispose()  # pyright: ignore[reportUnknownMemberType]
    except MarkedYAMLError as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else 1
        raise _invalid(path, line, exc.problem or "invalid YAML") from None
    except ReaderError as exc:
        line = source.count("\n", 0, exc.position) + 1
        raise _invalid(path, line, exc.reason) from None
    except YAMLError:
        raise _invalid(path, 1, "invalid YAML") from None


def _line_for(node: Node, location: Sequence[str | int]) -> int:
    for part in location:
        if isinstance(node, SequenceNode) and isinstance(part, int) and part < len(node.value):
            node = node.value[part]
        elif isinstance(node, MappingNode):
            child = next(
                (
                    value
                    for key, value in reversed(node.value)
                    if isinstance(key, ScalarNode) and key.value == part
                ),
                None,
            )
            if child is None:
                break
            node = child
        else:
            break
    return node.start_mark.line + 1


def _invalid(path: Path, line: int, reason: str, *, field: str = "") -> InvalidInputError:
    detail = f"{field}: {reason}" if field else reason
    return InvalidInputError(
        f"{path}:{line}: {detail}",
        context={"path": str(path), "line": line, "field": field, "reason": reason},
    )
