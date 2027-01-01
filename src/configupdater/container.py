"""Together with :mod:`~configupdater.block` this module forms the basis of
the class hierarchy in **ConfigUpdater**.

The :class:`Container` is the parent class of everything that can contain configuration
blocks, e.g. a section or the entire file itself.
"""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
from textwrap import indent
from typing import TYPE_CHECKING, Any, Generic, Self, TypeVar, cast

if TYPE_CHECKING:
    from .block import Block

T = TypeVar("T", bound="Block")


class Container(Generic[T]):
    """Abstract Mixin Class describing a container that holds blocks of type ``T``"""

    _structure: list[T]

    def __init__(self) -> None:
        self._structure = []

    def _repr_blocks(self) -> str:
        blocks = "\n".join(repr(block) for block in self._structure)
        blocks = indent(blocks, " " * 4)
        return f"[\n{blocks.rstrip()}\n]" if blocks.strip() else "[]"

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} {self._repr_blocks()}>"

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        clone = self._instantiate_copy()
        memo[id(self)] = clone
        return clone._copy_structure(self._structure, memo)

    def _copy_structure(self, structure: list[T], memo: dict[int, Any]) -> Self:
        """``__deepcopy__`` auxiliary method also useful with multi-inheritance"""
        self._structure = [b.attach(self) for b in deepcopy(structure, memo)]
        return self

    def _instantiate_copy(self) -> Self:
        """Auxiliary method that allows subclasses calling ``__deepcopy__``"""
        return self.__class__()  # allow overwrite for different init args

    @property
    def structure(self) -> list[T]:
        return self._structure

    @property
    def first_block(self) -> T | None:
        if self._structure:
            return self._structure[0]
        else:
            return None

    @property
    def last_block(self) -> T | None:
        if self._structure:
            return self._structure[-1]
        else:
            return None

    def _remove_block(self, idx: int) -> Self:
        """Remove block at index idx within container

        Use `.container_idx` of a block to get the index.
        Not meant for users, rather use block.detach() instead!
        """
        del self._structure[idx]
        return self

    def _ensure_newline_before(self, idx: int) -> int:
        """Insert a newline at index idx if the block before it doesn't end with one

        This happens after the last block of a file without a trailing newline.
        A block inserted there would otherwise be glued onto that line.

        Returns:
            index where the new block has to be inserted
        """
        from .block import Space

        # Resolve negative indices before insertion so a chained builder
        # advances from the actual position, even as the list grows.
        if idx < 0:
            idx = max(0, len(self._structure) + idx)
        idx = min(idx, len(self._structure))
        if idx > 0 and not str(self._structure[idx - 1]).endswith("\n"):
            space = Space(container=self)
            space._is_line_ending = True
            space.add_line("\n")
            # Every container (document and section) holds `Space` blocks
            self._structure.insert(idx, cast(T, space))
            idx += 1
        return idx

    def _render_blocks(self) -> str:
        """Separate blocks copied or moved from a file without a final newline."""
        from .block import Space

        parts: list[str] = []
        for block in self._structure:
            text = str(block)
            if not text:
                continue
            # A Space inserted by _ensure_newline_before already ends the
            # previous line. A blank line from the file must stay blank.
            if (
                parts
                and not parts[-1].endswith("\n")
                and not (isinstance(block, Space) and block._is_line_ending)
            ):
                parts.append("\n")
            parts.append(text)
        return "".join(parts)

    def iter_blocks(self) -> Iterator[T]:
        """Iterate over all blocks inside container."""
        return iter(self._structure)

    def __len__(self) -> int:
        """Number of blocks in container"""
        return len(self._structure)

    def append(self, block: T) -> Self:
        self._structure.append(block)
        return self
