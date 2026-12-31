"""What `dualeai` exports, and what its import does."""

import inspect
import logging
import subprocess
import sys
import typing
from collections.abc import Callable, Iterator
from types import FunctionType

import pytest

import dualeai
from dualeai import exceptions, types
from dualeai.models.task_outcome import TaskStatus

PUBLIC = {name: getattr(dualeai, name) for name in dualeai.__all__}


def callables() -> Iterator[tuple[str, Callable[..., object]]]:
    """Every function that a customer can call: the public ones, and the methods of the public classes."""
    for name, value in PUBLIC.items():
        if isinstance(value, FunctionType):
            yield name, value
        if inspect.isclass(value) and value.__module__.startswith("dualeai.") and ".models." not in value.__module__:
            for method, function in inspect.getmembers(value, inspect.isfunction):
                if not method.startswith("_") and function.__module__.startswith("dualeai."):
                    yield f"{name}.{method}", function


def classes_of(annotation: object) -> Iterator[type]:
    """Every class of this package that a type names, at any depth."""
    for part in typing.get_args(annotation):
        yield from classes_of(part)
    kind = typing.get_origin(annotation) or annotation
    if inspect.isclass(kind) and kind.__module__.startswith("dualeai"):
        yield kind


@pytest.mark.parametrize(("name", "function"), list(callables()), ids=lambda one: one if isinstance(one, str) else "")
def test_every_type_that_a_public_function_shows_can_be_imported_from_dualeai(
    name: str, function: Callable[..., object]
) -> None:
    shown = [*typing.get_overloads(function), function]
    named = {one for each in shown for hint in typing.get_type_hints(each).values() for one in classes_of(hint)}
    assert named <= set(filter(inspect.isclass, PUBLIC.values()))


def test_every_error_and_every_public_type_can_be_imported_from_dualeai() -> None:
    errors = {
        name for name, value in vars(exceptions).items() if inspect.isclass(value) and issubclass(value, Exception)
    }
    assert errors | set(types.__all__) <= set(dualeai.__all__)


def test_an_editor_proposes_every_status_of_a_task() -> None:
    words, _any_later_word = typing.get_args(typing.get_type_hints(types.TaskOutcome)["status"])
    assert set(typing.get_args(words)) == set(TaskStatus)


def test_the_import_and_a_new_client_print_nothing_and_leave_the_log_as_it_is() -> None:
    script = """
import logging
import dualeai, dualeai.testing

dualeai.create_sdk()
print([(one.name, one.level, one.handlers) for one in (logging.getLogger(), logging.getLogger("dualeai"))])
logging.getLogger("dualeai").warning("Seen without any set-up.")
"""
    command = [sys.executable, "-I", "-W", "error", "-c", script]
    ended = subprocess.run(command, capture_output=True, text=True, timeout=20, check=True)
    assert ended.stdout == f"[('root', {logging.WARNING}, []), ('dualeai', {logging.NOTSET}, [])]\n"
    assert ended.stderr == "Seen without any set-up.\n"
