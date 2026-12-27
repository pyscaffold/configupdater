"""Parser for configuration files (normally ``*.cfg/*.ini``)

A configuration file consists of sections, led by a "[section]" header,
and followed by "name: value" entries, with continuations and such in
the style of RFC 822.

The basic idea of **ConfigUpdater** is that a configuration file consists of
three kinds of building blocks: sections, comments and spaces for separation.
A section itself consists of three kinds of blocks: options, comments and
spaces. This gives us the corresponding data structures to describe a
configuration file.

A general block object contains the lines which were parsed and make up
the block. If a block object was not changed, then during writing the same
lines that were parsed will be used to express the block. In case a block,
e.g. an option, was changed, it is marked as `updated` and its values will
be transformed into a corresponding string during an update of a
configuration file.


.. note::

   ConfigUpdater is based on Python's ConfigParser source code, especially regarding
   this ``parser`` module.
   The main parsing rules and algorithm are preserved; however, ConfigUpdater implements
   its own modified version of the abstract syntax tree to support retaining comments
   and whitespace in an attempt to provide format-preserving document manipulation.
   The copyright and license of the original ConfigParser code are included as an
   attachment to ConfigUpdater's own license, at the root of the source code repository;
   see the file LICENSE.txt for details.
"""

from __future__ import annotations

import io
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from configparser import (
    DuplicateOptionError,
    DuplicateSectionError,
    MissingSectionHeaderError,
    NoOptionError,
    NoSectionError,
    ParsingError,
)
from itertools import islice, takewhile
from types import MappingProxyType as ReadOnlyMapping
from typing import Any, TypeVar, cast, overload

from .block import Block, Comment, Space
from .document import ConfigContent, Document
from .option import Option
from .section import Section

__all__ = [
    "DuplicateOptionError",
    "DuplicateSectionError",
    "InconsistentStateError",
    "MissingSectionHeaderError",
    "NoOptionError",
    "NoSectionError",
    "Parser",
    "ParsingError",
]

T = TypeVar("T")
E = TypeVar("E", bound=Exception)
D = TypeVar("D", bound=Document)

PathLike = str | bytes | os.PathLike[str] | os.PathLike[bytes]


def _line_separator(newlines: str | tuple[str, ...] | None) -> str | None:
    """The single line separator a text stream used, if it used only one.

    ``io.TextIOWrapper.newlines`` reports a string for a file with a single kind of
    line separator, a tuple for a file that mixes several and ``None`` for a file
    without any. Only an unambiguous separator is worth preserving, the callers fall
    back to the platform default otherwise.
    """
    return newlines if isinstance(newlines, str) else None


class InconsistentStateError(Exception):  # pragma: no cover (not expected to happen)
    """Internal parser error, some of the parsing algorithm's assumptions were
    violated, and the internal state machine ended up in an unpredicted state.
    """

    def __init__(
        self, msg: str, fpname: str = "<???>", lineno: int = -1, line: str = "???"
    ) -> None:
        super().__init__(msg)
        self.args = (msg, fpname, lineno, line)

    def __str__(self) -> str:
        (msg, fpname, lineno, line) = self.args
        return f"{msg}\n{fpname}({lineno}): {line!r}"


class Parser:
    """Parser for updating configuration files.

    ConfigUpdater's parser follows ConfigParser with some differences:

      * only a single config file can be updated at a time,
      * the original case of sections and keys is kept,
      * control over the position of a new section/key.

    The following features are **deliberately not** implemented:

      * interpolation of values,
      * propagation of parameters from the default section,
      * conversion of values,
      * passing key/value pairs with the ``defaults`` argument,
      * non-strict mode allowing duplicate sections and keys.
    """

    # Regular expressions for parsing section headers and options
    _SECT_TMPL: str = r"""
        \[                                 # [
        (?P<header>.+)                     # very permissive!
        \]                                 # ]
        (?P<raw_comment>.*)                # match any suffix
        """
    # The option templates are taken from Python 3.15's configparser, whose negative
    # lookaheads avoid quadratic backtracking on long lines (CPython gh-146333)
    _OPT_TMPL: str = r"""
        (?P<option>                        # very permissive!
            (?:(?!{delim})\S)*             # non-delimiter non-whitespace
            (?:(?:(?!{delim})\s)+          # optionally more
             (?:(?!{delim})\S)+)*)         #   space-separated words
        \s*(?P<vi>{delim})\s*              # any number of space/tab,
                                           # followed by any of the
                                           # allowed delimiters,
                                           # followed by any space/tab
        (?P<value>.*)$                     # everything up to eol
        """
    _OPT_NV_TMPL: str = r"""
        (?P<option>                        # very permissive!
            (?:(?!{delim})\S)*             # non-delimiter non-whitespace
            (?:(?:(?!{delim})\s)+          # optionally more
             (?:(?!{delim})\S)+)*)         #   space-separated words
        \s*(?:                             # any number of space/tab,
        (?P<vi>{delim})\s*                 # optionally followed by
                                           # any of the allowed
                                           # delimiters, followed by any
                                           # space/tab
        (?P<value>.*))?$                   # everything up to eol
        """
    # Compiled regular expression for matching sections
    SECTCRE = re.compile(_SECT_TMPL, re.VERBOSE)
    # Compiled regular expression for matching options with typical separators
    OPTCRE = re.compile(_OPT_TMPL.format(delim="=|:"), re.VERBOSE)
    # Compiled regular expression for matching options with optional values
    # delimited using typical separators
    OPTCRE_NV = re.compile(_OPT_NV_TMPL.format(delim="=|:"), re.VERBOSE)
    # Compiled regular expression for matching leading whitespace in a line
    NONSPACECRE = re.compile(r"\S")

    def __init__(
        self,
        allow_no_value: bool = False,
        *,
        delimiters: tuple[str, ...] = ("=", ":"),
        comment_prefixes: tuple[str, ...] = ("#", ";"),
        inline_comment_prefixes: tuple[str, ...] | None = None,
        strict: bool = True,
        empty_lines_in_values: bool = True,
        space_around_delimiters: bool = True,
        optionxform: Callable[[str], str] = str,
    ) -> None:
        """Constructor of the Parser

        Args:
            allow_no_value (bool): allow keys without a value, default False
            delimiters (tuple): delimiters for key/value pairs, default =, :
            comment_prefixes (tuple): prefixes of comments, default # and ;
            inline_comment_prefixes (tuple): prefixes of inline comments,
                default None
            strict (bool): each section must be unique as well as every key
                within a section, default True
            empty_lines_in_values (bool): if ``False``, each empty line marks the end
                of an option. Otherwise, internal empty lines of a multi-line option
                are kept as part of the value, default True
            space_around_delimiters (bool): add a space before and after the
                delimiter, default True
        """
        self._document: Document  # bind later
        self._optionxform_fn = optionxform
        self._lineno = -1
        self._fpname = "<???>"

        self._filename: str | bytes | None = None
        self._newline: str | None = None
        self._space_around_delimiters: bool = space_around_delimiters

        self._dict = dict  # no reason to let the user change this
        # keeping _sections to keep code aligned with ConfigParser but
        # _document takes the actual role instead. Only use self._document!
        self._sections: dict[str, dict[str, list[str] | None]] = self._dict()
        self._delimiters: tuple[str, ...] = tuple(delimiters)
        if delimiters == ("=", ":"):
            self._optcre = self.OPTCRE_NV if allow_no_value else self.OPTCRE
        else:
            d = "|".join(re.escape(d) for d in delimiters)
            if allow_no_value:
                self._optcre = re.compile(self._OPT_NV_TMPL.format(delim=d), re.VERBOSE)
            else:
                self._optcre = re.compile(self._OPT_TMPL.format(delim=d), re.VERBOSE)
        self._comment_prefixes: tuple[str, ...] = tuple(comment_prefixes or ())
        self._inline_comment_prefixes: tuple[str, ...] = tuple(
            inline_comment_prefixes or ()
        )
        self._strict = strict
        self._allow_no_value = allow_no_value
        self._empty_lines_in_values = empty_lines_in_values

    def _get_args(self) -> dict[str, Any]:
        args = (
            "allow_no_value",
            "delimiters",
            "comment_prefixes",
            "inline_comment_prefixes",
            "strict",
            "empty_lines_in_values",
            "space_around_delimiters",
        )
        return {attr: getattr(self, f"_{attr}") for attr in args}

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}: {self._get_args()!r}>"

    @property
    def syntax_options(self) -> Mapping[str, Any]:
        return ReadOnlyMapping(self._get_args())

    @property
    def newline(self) -> str | None:
        """Line separator used by the last read file, ``None`` if it had none or mixed
        several.
        """
        return self._newline

    @overload
    def read(self, filename: PathLike, encoding: str | None = None) -> Document: ...

    @overload
    def read(self, filename: PathLike, encoding: str, into: D) -> D: ...

    @overload
    def read(
        self, filename: PathLike, *, into: D, encoding: str | None = None
    ) -> D: ...

    def read(
        self,
        filename: PathLike,
        encoding: str | None = None,
        into: Document | None = None,
    ) -> Document:
        """Read and parse a filename.

        Args:
            filename (str): path to file
            encoding (Optional[str]): encoding of file, default None, i.e. the locale
                encoding (UTF-8 in UTF-8 mode) like in :func:`open`
            into (Optional[Document]): object to be populated with the parsed config
        """
        document = Document() if into is None else into
        encoding = io.text_encoding(encoding)
        with open(filename, encoding=encoding) as fp:
            self._read(fp, str(filename), document)
            self._newline = _line_separator(fp.newlines)
        self._filename = os.path.abspath(filename)
        return document

    @overload
    def read_file(self, f: Iterable[str], source: str | None) -> Document: ...

    @overload
    def read_file(self, f: Iterable[str], source: str | None, into: D) -> D: ...

    @overload
    def read_file(
        self, f: Iterable[str], *, into: D, source: str | None = None
    ) -> D: ...

    def read_file(
        self,
        f: Iterable[str],
        source: str | None = None,
        into: Document | None = None,
    ) -> Document:
        """Like read() but the argument must be a file-like object.

        The ``f`` argument must be iterable, returning one line at a time.
        Optional second argument is the ``source`` specifying the name of the
        file being read. If not given, it is taken from f.name. If ``f`` has no
        ``name`` attribute, ``<???>`` is used.

        Args:
            f: file-like object
            source (Optional[str]): reference name for file object, default None
            into (Optional[Document]): object to be populated with the parsed config
        """
        if isinstance(f, str):
            raise RuntimeError("f must be a file-like object, not string!")
        document = Document() if into is None else into
        if source is None:
            try:
                source = cast(str, cast(io.FileIO, f).name)
            except AttributeError:
                source = "<???>"
        self._read(f, source, document)
        self._newline = _line_separator(getattr(f, "newlines", None))
        return document

    @overload
    def read_string(self, string: str, source: str = "<string>") -> Document: ...

    @overload
    def read_string(self, string: str, source: str, into: D) -> D: ...

    @overload
    def read_string(self, string: str, *, into: D, source: str = "<string>") -> D: ...

    def read_string(
        self, string: str, source: str = "<string>", into: Document | None = None
    ) -> Document:
        """Read configuration from a given string.

        Args:
            string (str): string containing a configuration
            source (str): reference name for file object, default '<string>'
            into (Optional[Document]): object to be populated with the parsed config
        """
        sfile = io.StringIO(string)
        if into is None:
            return self.read_file(sfile, source)
        return self.read_file(sfile, source, into)

    def optionxform(self, string: str) -> str:
        fn = self._optionxform_fn
        return fn(string)

    @property
    def _last_block(self) -> ConfigContent | None:
        return self._document.last_block

    def _update_curr_block(self, block_type: type[Comment | Space]) -> Comment | Space:
        if isinstance(self._last_block, block_type):
            return self._last_block
        else:
            new_block = block_type(container=self._document)
            self._document.append(new_block)
            return new_block

    def _add_comment(self, line: str) -> None:
        if isinstance(self._last_block, Section):
            self._last_block.add_comment(line)
        else:
            self._update_curr_block(Comment).add_line(line)

    def _add_section(self, sectname: str, raw_comment: str, line: str) -> None:
        new_section = Section(
            sectname, container=self._document, raw_comment=raw_comment
        )
        new_section.add_line(line)
        self._document.append(new_section)

    def _add_option(
        self,
        key: str,
        vi: str | None,
        value: str | None,
        line: str,
        raw_comment: str = "",
    ) -> None:
        if not isinstance(self._last_block, Section):  # pragma: no cover
            msg = f"{self._last_block!r} should be Section"
            raise InconsistentStateError(msg, self._fpname, self._lineno, line)
        # A no-value option needs a delimiter if a value is assigned later.
        if vi is None and self._delimiters:
            vi = self._delimiters[0]
        entry = Option(
            key,
            value=None,
            delimiter=vi or "",  # vi is only None if there are no delimiters
            container=self._last_block,
            space_around_delimiters=self._space_around_delimiters,
            line=line,
            raw_comment=raw_comment,
        )
        # Initially add the value as further lines might follow
        entry.add_value(value)
        self._last_block.add_option(entry)

    def _add_option_line(self, line: str) -> None:
        last_section = self._last_block
        if not isinstance(last_section, Section):  # pragma: no cover
            msg = f"{last_section!r} should be Section"
            raise InconsistentStateError(msg, self._fpname, self._lineno, line)
        # if empty_lines_in_values is true, we later will merge options and whitespace
        # (in the _check_values_with_blank_lines function called at the end).
        # This allows option values to have empty new lines inside them
        # So for now we can add parts of option values to Space nodes, than we check if
        # that is an error or not.
        last_option = last_section.last_block
        # handle special case of unindented comment in multi-line value
        if isinstance(last_option, Comment):
            last_option, comment = (
                cast(Option, last_option.previous_block),
                last_option.detach(),
            )
            # move lines from comment to last option to keep it.
            for comment_line in comment.lines:
                last_option.add_line(comment_line)
        if not isinstance(last_option, (Option, Space)):  # pragma: no cover
            msg = f"{last_option!r} should be Option or Space"
            raise InconsistentStateError(msg, self._fpname, self._lineno, line)
        last_option.add_line(line)

    def _add_space(self, line: str) -> None:
        if isinstance(self._last_block, Section):
            self._last_block.add_space(line)
        else:
            self._update_curr_block(Space).add_line(line)

    def _read(self, fp: Iterable[str], fpname: str, into: Document) -> None:
        """Parse a sectioned configuration file.

        Each section in a configuration file contains a header, indicated by
        a name in square brackets (`[]`), plus key/value options, indicated by
        `name` and `value` delimited with a specific substring (`=` or `:` by
        default).

        Values can span multiple lines, as long as they are indented deeper
        than the first line of the value. Depending on the parser's mode, blank
        lines may be treated as parts of multiline values or ignored.

        Configuration files may include comments, prefixed by specific
        characters (`#` and `;` by default). Comments may appear on their own
        in an otherwise empty line or may be entered in lines holding values or
        section names.

        Note: This method was borrowed from ConfigParser and we keep this
        mess here as close as possible to the original messod (pardon
        this German pun) for consistency reasons and later upgrades.
        """
        self._document = into
        elements_added: set[str | tuple[str, str]] = set()
        cursect: dict[str, list[str] | None] | None = None  # None or dict
        sectname: str | None = None
        optname: str | None = None
        lineno = 0
        indent_level = 0
        e: Exception | None = None  # None, or an exception
        self._fpname = fpname
        for lineno, line in enumerate(fp, start=1):
            self._lineno = lineno
            comment_start: int | None = sys.maxsize
            # strip inline comments
            inline_prefixes = {p: -1 for p in self._inline_comment_prefixes}  # noqa: C420
            while comment_start == sys.maxsize and inline_prefixes:
                next_prefixes = {}
                for prefix, index in inline_prefixes.items():
                    index = line.find(prefix, index + 1)
                    if index == -1:
                        continue
                    next_prefixes[prefix] = index
                    if index == 0 or (index > 0 and line[index - 1].isspace()):
                        comment_start = min(comment_start, index)
                inline_prefixes = next_prefixes
            # strip full line comments, but unlike configparser
            # keep the indented ones in multi-line options as part of the value
            in_value = optname and len(line) - len(line.lstrip()) > indent_level
            for prefix in self._comment_prefixes:
                if line.strip().startswith(prefix) and not in_value:
                    comment_start = 0
                    self._add_comment(line)  # HOOK
                    break
            else:
                # a line holding only an inline comment, e.g. an indented one
                if comment_start != sys.maxsize and not line[:comment_start].strip():
                    self._add_comment(line)  # HOOK
            if comment_start == sys.maxsize:
                comment_start = None
            value = line[:comment_start].strip()
            if not value:
                if self._empty_lines_in_values:
                    # add empty line to the value, but only if there was no
                    # comment on the line
                    if (
                        comment_start is None
                        and cursect is not None
                        and optname
                        and cursect[optname] is not None
                    ):
                        cast(list[str], cursect[optname]).append("")  # joined later
                        if line.strip():
                            self._add_option_line(line)  # HOOK
                else:
                    # empty line marks end of value
                    indent_level = sys.maxsize
                if comment_start is None:
                    self._add_space(line)
                continue
            # continuation line?
            first_nonspace = self.NONSPACECRE.search(line)
            cur_indent_level = first_nonspace.start() if first_nonspace else 0
            if cursect is not None and optname and cur_indent_level > indent_level:
                values = cursect[optname]
                if values is not None:
                    values.append(value)
                    self._add_option_line(line)  # HOOK
                elif (
                    first_nonspace is not None
                    and first_nonspace.group(0) in self._comment_prefixes
                ):
                    # an indented comment can't continue an option without value
                    self._add_comment(line)  # HOOK
                else:
                    # ConfigParser raises MultilineContinuationError (Python 3.13+)
                    e = self._handle_error(e, fpname, lineno, line)
            # a section header or option header?
            else:
                indent_level = cur_indent_level
                # is it a section header?
                mo = self.SECTCRE.match(value)
                if mo:
                    sectname = mo.group("header")
                    if sectname in self._sections:
                        if self._strict and sectname in elements_added:
                            raise DuplicateSectionError(sectname, fpname, lineno)
                        cursect = self._sections[sectname]
                        elements_added.add(sectname)
                    else:
                        cursect = self._dict()
                        self._sections[sectname] = cursect
                        elements_added.add(sectname)
                    # So sections can't start with a continuation line
                    optname = None
                    self._add_section(sectname, mo.group("raw_comment"), line)  # HOOK
                # no section header in the file?
                elif cursect is None:
                    raise MissingSectionHeaderError(fpname, lineno, line)
                # an option line?
                else:
                    mo = self._optcre.match(value)
                    if mo:
                        optname, vi, optval = mo.group("option", "vi", "value")
                        if not optname:
                            e = self._handle_error(e, fpname, lineno, line)
                        # optname = self.optionxform(optname.rstrip())
                        # keep original case of key
                        optname = optname.rstrip()
                        if sectname is None:  # pragma: no cover
                            msg = f"Could not find the section name for {optname}"
                            raise InconsistentStateError(msg, fpname, lineno, line)
                        # but find duplicates by the transformed key like ConfigParser
                        optkey = self.optionxform(optname)
                        if self._strict and (sectname, optkey) in elements_added:
                            args = (sectname, optkey, fpname, lineno)
                            raise DuplicateOptionError(*args)
                        elements_added.add((sectname, optkey))
                        # This check is fine because the OPTCRE cannot
                        # match if it would set optval to None
                        if optval is not None:
                            optval = optval.strip()
                            cursect[optname] = [optval]
                        else:
                            # valueless option handling
                            cursect[optname] = None
                        raw_comment = (
                            line[len(line[:comment_start].rstrip()) :].rstrip("\r\n")
                            if comment_start is not None
                            else ""
                        )
                        self._add_option(
                            optname, vi, optval, line, raw_comment=raw_comment
                        )  # HOOK
                    else:
                        # a non-fatal parsing error occurred. set up the
                        # exception but keep going. the exception will be
                        # raised at the end of the file and will contain a
                        # list of all bogus lines
                        e = self._handle_error(e, fpname, lineno, line)
        # if any parsing errors occurred, raise an exception
        if e:
            raise e
        # if empty_lines_in_values is true, we have to eliminate spurious newlines
        if self._empty_lines_in_values:
            self._check_values_with_blank_lines()

    def _handle_error(
        self, exc: E | None, fpname: str, lineno: int, line: str
    ) -> ParsingError | E:
        e = exc or ParsingError(fpname)
        if hasattr(e, "append"):
            e.append(lineno, repr(line))
            # ^  the typechecker cannot handle hasattr
        return e

    def _check_values_with_blank_lines(self) -> None:
        for section in self._document.section_blocks():
            for option in section.option_blocks():
                # Value lines after a blank line are in space blocks, which may be
                # separated by unindented comments
                following = islice(section.structure, option.container_idx + 1, None)
                blocks = list(takewhile(lambda b: not isinstance(b, Option), following))
                while blocks and not self._has_value_line(blocks[-1]):
                    blocks.pop()
                if blocks:
                    self._merge_option_with_blocks(option, blocks)

    def _has_value_line(self, block: Block) -> bool:
        return isinstance(block, Space) and bool("".join(block.lines).strip())

    def _merge_option_with_blocks(
        self, option: Option, blocks: Sequence[Block]
    ) -> None:
        *inner_blocks, space = blocks
        value_lines = [line for block in inner_blocks for line in block.detach().lines]
        last_val_idx = max(i for i, line in enumerate(space.lines) if line.strip())
        value_lines.extend(space.lines[: last_val_idx + 1])
        del space.lines[: last_val_idx + 1]
        option._values.append("\n".join(line.strip() for line in value_lines))
        option._multiline_value_joined = False
        option.lines.extend(value_lines)
