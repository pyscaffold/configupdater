import configparser
import copy
import os.path
import subprocess
import sys
from configparser import ConfigParser
from io import StringIO
from textwrap import dedent

import pytest

from configupdater import (
    AlreadyAttachedError,
    AssignMultilineValueError,
    Comment,
    ConfigUpdater,
    DuplicateOptionError,
    DuplicateSectionError,
    MissingSectionHeaderError,
    NoConfigFileReadError,
    NoneValueDisallowed,
    NoOptionError,
    NoSectionError,
    NotAttachedError,
    Option,
    ParsingError,
    Section,
    Space,
)


def test_read_write_no_changes(setup_cfg_path, setup_cfg):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    assert str(updater) == setup_cfg


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize(
    "config",
    [
        "",
        "[one]\nkey = 1\n",
        "[one]\nkey = 1\n[two]\nkey = 2\n[three]\nkey = 3\n",
        "# preamble\n\n[one]\nkey = 1\n\n[two]\nkey = 2\n",
    ],
)
def test_clear_detaches_all_document_blocks(config, reload):
    updater = ConfigUpdater().read_string(config)
    blocks = list(updater.iter_blocks())
    sections = list(updater.iter_sections())
    original_values = updater.to_dict()

    if reload:
        updater.read_string("[replacement]\nvalue = new\n")
        assert updater.sections() == ["replacement"]
    else:
        reference = ConfigParser()
        reference.read_string(config)
        reference.clear()
        updater.clear()
        assert str(updater) == ""
        assert updater.sections() == reference.sections() == []

    for block in blocks:
        assert not block.has_container()
    other = ConfigUpdater()
    for section in sections:
        assert all(option.container is section for option in section.iter_options())
        other.add_section(section)
        assert section.container is other
    assert other.to_dict() == original_values


@pytest.mark.parametrize("method", ["del", "pop", "remove_section"])
def test_removed_section_is_detached(method):
    config = "[one]\nkey = 1\n[two]\nkey = 2\n"
    updater = ConfigUpdater().read_string(config)
    section = updater["one"]
    reference = ConfigParser()
    reference.read_string(config)
    reference.remove_section("one")

    if method == "del":
        del updater["one"]
    elif method == "pop":
        assert updater.pop("one") is section
    else:
        assert updater.remove_section("one") is True

    assert not section.has_container()
    assert updater.sections() == reference.sections() == ["two"]
    assert str(updater) == "[two]\nkey = 2\n"
    assert all(option.container is section for option in section.iter_options())
    other = ConfigUpdater()
    other.add_section(section)
    assert section.container is other
    assert other.to_dict() == {"one": {"key": "1"}}


def test_read_file_like(setup_cfg_path):
    updater = ConfigUpdater()
    with open(setup_cfg_path) as fp:
        updater.read_file(fp)
    fp = StringIO()
    updater.read_file(fp)


def test_update_no_changes(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    old_mtime = os.path.getmtime(setup_cfg_path)
    updater.update_file()
    new_mtime = os.path.getmtime(setup_cfg_path)
    assert old_mtime != new_mtime


def test_updater_to_dict(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    parser = ConfigParser()
    parser.read(setup_cfg_path)
    parser_dict = {sect: dict(parser[sect]) for sect in parser.sections()}
    assert updater.to_dict() == parser_dict


def test_update_no_cfg():
    updater = ConfigUpdater()
    with pytest.raises(NoConfigFileReadError):
        updater.update_file()


def test_update_file_issue_68(tmp_path):
    # allow_no_value = False
    file = tmp_path / "file.cfg"
    file.write_text("[section]")
    with open(file) as fp:
        cfg = ConfigUpdater(allow_no_value=False).read_file(fp)
    cfg.set("section", "option")
    with pytest.warns(
        NoneValueDisallowed, match="<option = None>, the option is omitted"
    ):
        # A warning is issued, but the method will not fail
        cfg.update_file()
    assert file.read_text().strip() == "[section]"

    # allow_no_value = True
    file.write_text("[section]")
    with open(file) as fp:
        cfg = ConfigUpdater(allow_no_value=True).read_file(fp)
    cfg.set("section", "option")
    cfg.update_file()
    assert file.read_text().strip() == "[section]\noption"


def test_quoted_values_issue_132():
    # INI has no string delimiters, so the quotes are simply part of the value
    values = {
        "skipSaveTrainName": "true",
        "vendor": "Delphi",
        "skipCheckSignatureAndVariant": "true",
        "region": "Europe",
        "region2": "RoW",
        "region3": "USA",
    }
    updater = ConfigUpdater()
    updater.add_section("common")
    for key, value in values.items():
        updater["common"][key] = f'"{value}"'

    expected = dedent(
        """\
        [common]
        skipSaveTrainName = "true"
        vendor = "Delphi"
        skipCheckSignatureAndVariant = "true"
        region = "Europe"
        region2 = "RoW"
        region3 = "USA"
        """
    )
    assert str(updater) == expected


NON_ASCII_CFG = """\
[metadata]
author = Jürgen Weiß
description = Ça va, señor?
"""
NON_ASCII_UPDATED = NON_ASCII_CFG.replace("Ça va", "Grüß Gott")


# utf-16 differs from every locale encoding, latin-1 at least from UTF-8
@pytest.mark.parametrize("encoding", ["latin-1", "utf-16"])
def test_update_file_keeps_encoding_of_read(tmp_path, encoding):
    file = tmp_path / "file.cfg"
    file.write_text(NON_ASCII_CFG, encoding=encoding)
    updater = ConfigUpdater().read(file, encoding=encoding)
    assert str(updater) == NON_ASCII_CFG

    updater["metadata"]["description"] = "Grüß Gott, señor?"
    updater.update_file()
    assert file.read_text(encoding=encoding) == NON_ASCII_UPDATED

    clone = copy.deepcopy(updater)
    file.write_text(NON_ASCII_CFG, encoding=encoding)
    clone.update_file()
    assert file.read_text(encoding=encoding) == NON_ASCII_UPDATED


@pytest.mark.parametrize("encoding", ["latin-1", "utf-16"])
def test_update_file_keeps_encoding_of_read_file(tmp_path, encoding):
    file = tmp_path / "file.cfg"
    file.write_text(NON_ASCII_CFG, encoding=encoding)
    with open(file, encoding=encoding) as fp:
        updater = ConfigUpdater().read_file(fp)
    updater["metadata"]["description"] = "Grüß Gott, señor?"
    updater.update_file()
    assert file.read_text(encoding=encoding) == NON_ASCII_UPDATED


def test_update_file_after_read_string_keeps_file_and_encoding(tmp_path):
    file = tmp_path / "file.cfg"
    file.write_text("[section]\n", encoding="utf-16")
    updater = ConfigUpdater().read(file, encoding="utf-16")
    updater.read_string(NON_ASCII_CFG)
    updater.read_file(StringIO(NON_ASCII_UPDATED))  # no `name`, nothing changes
    updater.update_file()
    assert file.read_text(encoding="utf-16") == NON_ASCII_UPDATED


# The line separator of the file is not part of the document, which is always LF, so
# these tests compare the bytes on disk instead of the text of the updater.
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_update_file_keeps_line_separator_of_read(tmp_path, newline):
    file = tmp_path / "file.cfg"
    original = NON_ASCII_CFG.replace("\n", newline)
    updated = NON_ASCII_UPDATED.replace("\n", newline)
    file.write_bytes(original.encode("utf-8"))
    updater = ConfigUpdater().read(file, encoding="utf-8")
    assert str(updater) == NON_ASCII_CFG  # the document itself is not affected

    updater.update_file()  # an update without changes leaves the file alone
    assert file.read_bytes() == original.encode("utf-8")

    updater["metadata"]["description"] = "Gr\u00fc\u00df Gott, se\u00f1or?"
    updater.update_file()
    assert file.read_bytes() == updated.encode("utf-8")

    clone = copy.deepcopy(updater)
    file.write_bytes(original.encode("utf-8"))
    clone.update_file()
    assert file.read_bytes() == updated.encode("utf-8")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_update_file_keeps_line_separator_of_read_file(tmp_path, newline):
    file = tmp_path / "file.cfg"
    original = NON_ASCII_CFG.replace("\n", newline)
    updated = NON_ASCII_UPDATED.replace("\n", newline)
    file.write_bytes(original.encode("utf-8"))
    with open(file, encoding="utf-8") as fp:
        updater = ConfigUpdater().read_file(fp)
    updater["metadata"]["description"] = "Gr\u00fc\u00df Gott, se\u00f1or?"
    updater.update_file()
    assert file.read_bytes() == updated.encode("utf-8")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_update_file_after_read_string_keeps_line_separator(tmp_path, newline):
    file = tmp_path / "file.cfg"
    file.write_bytes(NON_ASCII_CFG.replace("\n", newline).encode("utf-8"))
    updater = ConfigUpdater().read(file, encoding="utf-8")
    updater.read_string(NON_ASCII_UPDATED.replace("\n", newline))
    updater.update_file()
    assert file.read_bytes() == NON_ASCII_UPDATED.replace("\n", newline).encode()


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_update_file_after_read_file_without_translation(tmp_path, newline):
    """A stream opened with ``newline=""`` hands the parser the lines as they are."""
    file = tmp_path / "file.cfg"
    original = NON_ASCII_CFG.replace("\n", newline)
    updated = NON_ASCII_UPDATED.replace("\n", newline)
    file.write_bytes(original.encode("utf-8"))
    with open(file, encoding="utf-8", newline="") as fp:
        updater = ConfigUpdater().read_file(fp)
    assert str(updater) == original  # the document keeps the lines it was given

    updater.update_file()  # and they are not doubled on the way out
    assert file.read_bytes() == original.encode("utf-8")

    updater["metadata"]["description"] = "Gr\u00fc\u00df Gott, se\u00f1or?"
    updater.update_file()
    assert file.read_bytes() == updated.encode("utf-8")


def test_write_keeps_line_endings_of_document(tmp_path):
    """Only `update_file` changes line endings, `write` leaves them as they are."""
    file = tmp_path / "file.cfg"
    original = NON_ASCII_CFG.replace("\n", "\r\n").encode("utf-8")
    file.write_bytes(original)
    with open(file, encoding="utf-8", newline="") as fp:
        updater = ConfigUpdater().read_file(fp)
    with open(file, "w", encoding="utf-8", newline="") as fp:
        updater.write(fp)
    assert file.read_bytes() == original


def test_update_file_normalizes_a_carriage_return_in_a_value(tmp_path):
    file = tmp_path / "file.cfg"
    file.write_bytes(b"[s]\r\no = v\r\n")
    updater = ConfigUpdater().read(file, encoding="utf-8")
    updater["s"]["o"] = "x\r"  # a bare CR is not a multi-line value
    updater.update_file()
    assert file.read_bytes() == b"[s]\r\no = x\r\n"


def test_update_file_without_line_separator_keeps_the_file(tmp_path):
    file = tmp_path / "file.cfg"
    file.write_bytes(b"[section]")
    updater = ConfigUpdater().read(file, encoding="utf-8")
    updater.update_file()
    assert file.read_bytes() == b"[section]"


def test_update_file_with_mixed_line_separators_uses_platform_default(tmp_path):
    file = tmp_path / "file.cfg"
    file.write_bytes(b"[section]\r\nkey = value\n")
    updater = ConfigUpdater().read(file, encoding="utf-8")
    updater.update_file()
    expected = f"[section]{os.linesep}key = value{os.linesep}"
    assert file.read_bytes() == expected.encode("utf-8")


@pytest.mark.parametrize("encoding", ["ascii", "latin-1"])
@pytest.mark.parametrize("read_method", ["read", "read_file"])
@pytest.mark.parametrize("validate", [False, True])
def test_update_file_preserves_original_on_encoding_error(
    tmp_path, encoding, read_method, validate
):
    file = tmp_path / "file.cfg"
    original = b"# keep this comment\n[section]\nkey = original\n"
    file.write_bytes(original)
    updater = ConfigUpdater()
    if read_method == "read":
        updater.read(file, encoding=encoding)
    else:
        with file.open(encoding=encoding) as stream:
            updater.read_file(stream)
    updater["section"]["key"] = "snowman: \u2603"

    with pytest.raises(UnicodeEncodeError, match="can't encode"):
        updater.update_file(validate=validate)

    assert file.read_bytes() == original
    updater["section"]["key"] = "recovered"
    assert updater.update_file(validate=validate) is updater
    assert file.read_text(encoding=encoding) == original.decode().replace(
        "key = original", "key = recovered"
    )


def test_update_file_preserves_original_when_custom_write_fails(tmp_path):
    class FailingWriter(ConfigUpdater):
        def write(self, fp, validate=True):
            super().write(fp, validate=validate)
            raise RuntimeError("serialization interrupted")

    file = tmp_path / "file.cfg"
    original = b"[section]\nkey = original\n"
    file.write_bytes(original)
    updater = FailingWriter().read(file, encoding="utf-8")
    updater["section"]["key"] = "changed"

    with pytest.raises(RuntimeError, match="serialization interrupted"):
        updater.update_file()

    assert file.read_bytes() == original


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-32"])
def test_update_file_preserves_encoding_and_bom(tmp_path, encoding):
    file = tmp_path / "file.cfg"
    text = "# keep this comment\n[section]\nkey = original\n"
    file.write_text(text, encoding=encoding)
    updater = ConfigUpdater().read(file, encoding=encoding)
    updater["section"]["key"] = "snowman: \u2603"
    expected = text.replace("key = original", "key = snowman: \u2603")

    assert updater.update_file() is updater

    assert file.read_bytes() == expected.replace("\n", os.linesep).encode(encoding)
    assert ConfigUpdater().read(file, encoding=encoding).to_dict() == updater.to_dict()


def test_encoding_warning_points_to_caller(tmp_path):
    # `-X warn_default_encoding` (PEP 597) cannot be enabled in a running interpreter
    file = tmp_path / "file.cfg"
    file.write_text("[section]\n")
    script = tmp_path / "script.py"
    script.write_text(
        dedent(
            """\
            import configparser, sys, warnings
            from configupdater import ConfigUpdater, Parser

            class NamedLines(list):  # has a name, but no encoding
                name = sys.argv[1]

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                configparser.ConfigParser().read(sys.argv[1])  # line 9
                Parser().read(sys.argv[1])  # line 10
                updater = ConfigUpdater().read(sys.argv[1])  # line 11
                updater.update_file()  # no warning, the encoding is known
                updater.read_file(NamedLines(["[section]\\n"]))
                updater.update_file()  # line 14
            for w in caught:
                print(w.category.__name__, w.filename, w.lineno, sep="|")
            """
        )
    )
    result = subprocess.run(
        [sys.executable, "-X", "warn_default_encoding", str(script), str(file)],
        capture_output=True,
        text=True,
        check=True,
    )
    caught = [line.split("|") for line in result.stdout.splitlines()]
    assert caught == [["EncodingWarning", str(script), str(n)] for n in (9, 10, 11, 14)]


def test_str(setup_cfg_path, setup_cfg):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    output = str(updater)
    assert output == setup_cfg


def test_has_section(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    assert updater.has_section("metadata")
    assert not updater.has_section("nonexistent_section")


def test_contains_section(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    assert "metadata" in updater


def test_sections(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    exp_sections = [
        "metadata",
        "options",
        "options.packages.find",
        "options.extras_require",
        "test",
        "tool:pytest",
        "aliases",
        "bdist_wheel",
        "build_sphinx",
        "devpi:upload",
        "flake8",
        "pyscaffold",
    ]
    assert updater.sections() == exp_sections


def test_len_updater(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    # we test the number of blocks, not sections
    assert len(updater) == 14


def test_iter_section(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    # iter_blocks will give us everything, iter_sections just the section objects and
    # __iter__ should work as iter_blocks
    assert len([*updater.iter_blocks()]) == 14
    assert len([*updater.iter_sections()]) == 12
    assert len([*updater]) == 12


def test_iter_items_section(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)

    result = [k for k, v in updater["metadata"].items()]
    assert result == [
        "name",
        "description",
        "author",
        "author-email",
        "license",
        "url",
        "long-description",
        "platforms",
        "classifiers",
    ]


def test_get_section(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    section = updater["metadata"]
    assert section._structure
    with pytest.raises(KeyError):
        updater["non_existent_section"]

    # `get_section` is equivalent to dict.get
    assert updater.get_section("non_existent_section") is None
    default = {}
    assert updater.get_section("non_existent_section", default) is default


def test_section_to_dict(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    parser = ConfigParser()
    parser.read(setup_cfg_path)
    updater_dict = updater["metadata"].to_dict()
    parser_dict = dict(parser["metadata"])
    assert updater_dict == parser_dict


def test_has_option(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    assert updater.has_option("metadata", "author")
    assert not updater.has_option("metadata", "coauthor")
    assert not updater.has_option("nonexistent_section", "key")


def test_contains_options(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    section = updater["metadata"]
    assert "author" in section
    assert "wrong_option" not in section


def test_len_section(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    section = updater["metadata"]
    # we test the number of blocks in section
    assert len(section) == 12


def test_len_option(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    option = updater["metadata"]["classifiers"]
    assert len(option.lines) == 3


def test_iter_option(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    section = updater["metadata"]
    # iter_blocks will give us everything, iter_options just the option objects and
    # __iter__ should work as iter_blocks
    assert len([*section.iter_blocks()]) == 12
    assert len([*section.iter_options()]) == 9
    assert len([*section]) == 9


def test_get_options(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    options = updater.options("options.packages.find")
    exp_options = ["where", "exclude"]
    assert options == exp_options
    with pytest.raises(NoSectionError):
        updater.options("non_existent_section")

    # Section objects also have a "get" method similar to dict
    section = updater["metadata"]
    assert section.get("name").value == "configupdater"
    assert section.get("non_existent_option") is None
    assert section.get("non_existent_option", []) == []


def test_items(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    sect_names, sects = zip(*updater.items(), strict=True)
    exp_sect_namess = [
        "metadata",
        "options",
        "options.packages.find",
        "options.extras_require",
        "test",
        "tool:pytest",
        "aliases",
        "bdist_wheel",
        "build_sphinx",
        "devpi:upload",
        "flake8",
        "pyscaffold",
    ]
    assert list(sect_names) == exp_sect_namess
    assert all(isinstance(s, Section) for s in sects)

    opt_names, opts = zip(*updater.items("devpi:upload"), strict=True)
    exp_opt_names = ["no-vcs", "formats"]
    assert list(opt_names) == exp_opt_names
    assert all(isinstance(o, Option) for o in opts)


def test_items_of_missing_section():
    config = "[section]\nkey = value\n"
    parser = ConfigParser()
    parser.read_string(config)
    with pytest.raises(NoSectionError, match="No section: 'missing'"):
        parser.items("missing")
    updater = ConfigUpdater().read_string(config)
    with pytest.raises(NoSectionError, match="No section: 'missing'"):
        updater.items("missing")


def test_get_method(setup_cfg_path):
    updater = ConfigUpdater()
    updater.read(setup_cfg_path)
    value = updater.get("metadata", "license").value
    assert value == "mit"
    with pytest.raises(NoSectionError):
        updater.get("non_existent_section", "license")
    with pytest.raises(NoOptionError):
        updater.get("metadata", "wrong_key")
    assert updater.get("metadata", "wrong_key", fallback=None) is None


test1_cfg_in = """
[default]
key = 1
"""

test1_cfg_out = """
[default]
key = 2
"""

test1_cfg_out_added = """
[default]
key = 1
other_key = 3
"""

test1_cfg_out_none = """
[default]
key
"""

test1_cfg_out_removed = """
[default]
"""

test1_cfg_out_values = """
[default]
key =
    param1
    param2
"""


def test_get_option():
    updater = ConfigUpdater()
    updater.read_string(test1_cfg_in)
    updater.read_string(test1_cfg_in)
    option = updater["default"]["key"]
    assert option.value == "1"
    with pytest.raises(KeyError):
        updater["default"]["wrong_key"]


def test_value_change():
    updater = ConfigUpdater()
    updater.read_string(test1_cfg_in)
    assert updater["default"]["key"].value == "1"
    updater["default"]["key"].value = "2"
    assert str(updater) == test1_cfg_out
    # try another way
    section = updater["default"]
    section["key"] = "1"
    assert str(updater) == test1_cfg_in


def test_remove_option():
    updater = ConfigUpdater()
    updater.read_string(test1_cfg_in)
    updater.remove_option("default", "key")
    assert str(updater) == test1_cfg_out_removed
    updater.remove_option("default", "non_existent_key")
    updater.read_string(test1_cfg_in)
    del updater["default"]["key"]
    assert str(updater) == test1_cfg_out_removed
    with pytest.raises(NoSectionError):
        updater.remove_option("wrong_section", "key")


def test_set_option():
    updater = ConfigUpdater(allow_no_value=True)
    updater.read_string(test1_cfg_in)
    updater.set("default", "key", "1")
    assert updater["default"]["key"].value == "1"
    updater.set("default", "key", 2)
    assert updater["default"]["key"].value == 2
    assert str(updater) == test1_cfg_out
    updater.set("default", "key")
    assert updater["default"]["key"].value is None
    assert str(updater) == test1_cfg_out_none
    updater.read_string(test1_cfg_in)
    updater.set("default", "other_key", 3)
    assert str(updater) == test1_cfg_out_added
    updater.read_string(test1_cfg_in)
    values = ["param1", "param2"]
    updater["default"]["key"].set_values(values)
    assert str(updater) == test1_cfg_out_values
    assert values == ["param1", "param2"]  # non destructive operation
    with pytest.raises(NoSectionError):
        updater.set("wrong_section", "key", "1")
    new_option = copy.deepcopy(updater["default"]["key"])
    updater["default"]["key"] = new_option
    assert updater["default"]["key"] is new_option
    new_option = copy.deepcopy(updater["default"]["key"])
    new_option.key = "wrong_key"
    with pytest.raises(ValueError, match="does not equal option key"):
        updater["default"]["key"] = new_option


def test_section_set_option():
    updater = ConfigUpdater(allow_no_value=True)
    updater.read_string(test1_cfg_in)
    default_sec = updater["default"]
    default_sec.set("key", "1")
    assert default_sec["key"].value == "1"
    default_sec.set("key", 2)
    assert default_sec["key"].value == 2
    assert str(default_sec) == test1_cfg_out[1:]
    default_sec.set("key")
    assert default_sec["key"].value is None
    assert str(default_sec) == test1_cfg_out_none[1:]
    updater.read_string(test1_cfg_in)
    default_sec = updater["default"]
    default_sec.set("other_key", 3)
    assert str(default_sec) == test1_cfg_out_added[1:]
    updater.read_string(test1_cfg_in)
    default_sec = updater["default"]
    values = ["param1", "param2"]
    default_sec["key"].set_values(values)
    assert str(default_sec) == test1_cfg_out_values[1:]
    assert values == ["param1", "param2"]  # non destructive operation


def test_del_option():
    updater = ConfigUpdater()
    updater.read_string(test1_cfg_in)
    del updater["default"]["key"]
    assert str(updater) == "\n[default]\n"
    with pytest.raises(KeyError):
        del updater["default"]["key"]


test2_cfg_in = """
[section1]
key = 1

[section2]
key = 2
"""

test2_cfg_out = """
[section1]
key = 1

"""


def test_del_section():
    updater = ConfigUpdater()
    updater.read_string(test2_cfg_in)
    del updater["section2"]
    assert str(updater) == test2_cfg_out
    with pytest.raises(KeyError):
        del updater["section2"]


test_wrong_cfg = """
[strange section]
a
"""


def test_handle_error():
    updater = ConfigUpdater(allow_no_value=False)
    with pytest.raises(ParsingError):
        updater.read_string(test_wrong_cfg)


def test_validate_format(setup_cfg_path):
    updater = ConfigUpdater(allow_no_value=True)
    updater.read(setup_cfg_path)
    updater.validate_format(allow_no_value=False)
    updater.set("metadata", "author")
    with pytest.raises(ParsingError):
        updater.validate_format(allow_no_value=False)


def test_validate_format_propagates_kwargs(setup_cfg_path):
    updater = ConfigUpdater(allow_no_value=True)
    updater.read(setup_cfg_path)
    updater.set("pyscaffold", "namespace")
    assert updater["pyscaffold"]["namespace"].value is None
    assert str(updater["pyscaffold"]["namespace"]) == "namespace\n"  # no `=` sign
    assert updater.validate_format() is True


test3_cfg_in = """
[section]
key = 1
"""

test3_cfg_out = """
# comment of section
[section]
key = 1
# comment after section
"""


def test_add_before_after_comment():
    updater = ConfigUpdater()
    updater.read_string(test3_cfg_in)
    updater["section"].add_before.comment("comment of section")
    updater["section"].add_after.comment("# comment after section\n")
    assert str(updater) == test3_cfg_out


test4_cfg_in = """
[section]
key1 = 1
"""

test4_cfg_out = """
[section]
key0 = 0
key1 = 1
key2
"""


def test_add_before_after_option():
    updater = ConfigUpdater(allow_no_value=True)
    updater.read_string(test4_cfg_in)
    with pytest.raises(ValueError, match="only be added inside a section"):
        updater["section"].add_before.option("key0", 0)
    updater["section"]["key1"].add_before.option("key0", 0)
    updater["section"]["key1"].add_after.option("key2")
    assert str(updater) == test4_cfg_out


def test_add_option_with_delimiter_and_spaces():
    updater = ConfigUpdater(delimiters=("=", ":"), space_around_delimiters=False)
    updater.read_string("[section]\nkey1=1\n")
    builder = updater["section"]["key1"].add_after
    builder.option("key2", "2", delimiter=":")
    builder.option("key3", "3", space_around_delimiters=True)
    builder.option("key4", "4")
    assert str(updater) == "[section]\nkey1=1\nkey2:2\nkey3 = 3\nkey4=4\n"
    parser = ConfigParser(delimiters=("=", ":"))
    parser.read_string(str(updater))
    assert dict(parser["section"]) == {
        "key1": "1",
        "key2": "2",
        "key3": "3",
        "key4": "4",
    }
    # Other keyword arguments of Option make no sense here and used to be ignored
    with pytest.raises(TypeError, match="unexpected keyword argument 'line'"):
        builder.option("key5", "5", line="key5 = 5\n")


test5_cfg_in = """
[section0]
key0 = 0
[section1]
key1 = 1
key2 = 2
"""


test5_cfg_out = """
[section0]
key0 = 0


[section1]
key1 = 1

key2 = 2
"""


def test_add_before_after_space():
    updater = ConfigUpdater()
    updater.read_string(test5_cfg_in)
    updater["section1"].add_before.space(2)
    updater["section1"]["key1"].add_after.space(1)
    assert str(updater) == test5_cfg_out


test6_cfg_in = """
[section0]
key0 = 0
[section2]
key1 = 1
key2 = 2
"""


test6_cfg_out = """
[section0]
key0 = 0
[section1]
key1 = 42
[section2]
key1 = 1
key2 = 2

[section3]
"""


test6_cfg_out_new_sect = """
[section0]
key0 = 0
[section2]
key1 = 1
key2 = 2
[new_section]
key0 = 0
"""


def test_add_before_after_section():
    updater = ConfigUpdater()
    updater.read_string(test6_cfg_in)
    with pytest.raises(ValueError, match="only be added at section level"):
        updater["section2"]["key1"].add_before.section("section1")
    updater["section2"].add_before.section("section1")
    updater["section1"]["key1"] = 42
    updater["section2"].add_after.space(1).section("section3")
    assert str(updater) == test6_cfg_out
    with pytest.raises(ValueError, match="must be a string or Section"):
        updater["section2"].add_before.section(updater["section2"]["key1"])
    updater.read_string(test6_cfg_in)
    sect_updater = ConfigUpdater()
    sect_updater.read_string(test6_cfg_in)
    section = sect_updater["section0"]
    section.name = "new_section"
    updater["section2"].add_after.section(section.detach())
    assert str(updater) == test6_cfg_out_new_sect
    with pytest.raises(DuplicateSectionError):
        updater["section2"].add_after.section(section)


test7_cfg_in = """
[section0]
key0 = 0

[section1]
key1 = 42
"""


test7_cfg_out = """
[section0]
key0 = 0

[section1]
key1 = 42
[section2]
key1 = 1
"""


def test_add_section():
    updater = ConfigUpdater()
    updater.read_string(test7_cfg_in)
    with pytest.raises(DuplicateSectionError):
        updater.add_section("section1")
    updater.add_section("section2")
    updater["section2"]["key1"] = 1
    assert str(updater) == test7_cfg_out
    with pytest.raises(ValueError, match="must be a string or Section"):
        updater.add_section(updater["section2"]["key1"])


def test_add_section_no_trailing_newline():
    updater = ConfigUpdater()
    updater.read_string("[section1]\noption1 = value1\noption2 = value2")
    updater.add_section("section2")
    result = str(updater)
    assert "value2\n[section2]" in result
    assert "value2[section2]" not in result


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    "body", ["", "{nl}key : value", "{nl}# tail", "{nl}key = one{nl}  two"]
)
@pytest.mark.parametrize(
    ("method", "added"),
    [
        ("option", "new_key = v\n"),
        ("comment", "# note\n"),
        ("space", "\n"),
        ("section", "[t]\n"),
    ],
)
def test_builder_no_trailing_newline(newline, body, method, added):
    original = "[s]" + body.format(nl=newline)
    updater = ConfigUpdater().read_string(original)
    expected = ConfigParser(interpolation=None)
    expected.read_string(original)
    section = updater["s"]
    builder = section.insert_at(len(section.structure))
    if method == "option":
        builder.option("new_key", "v")
        expected.set("s", "new_key", "v")
    elif method == "comment":
        builder.comment("note")
    elif method == "space":
        builder.space()
    else:
        section.add_after.section("t")
        expected.add_section("t")
    assert str(updater) == original + "\n" + added
    parser = ConfigParser(interpolation=None)
    parser.read_string(str(updater))
    assert {s: dict(parser[s]) for s in parser} == {
        s: dict(expected[s]) for s in expected
    }


def test_builder_insert_at_start_no_trailing_newline():
    updater = ConfigUpdater().read_string("[s]\nkey = v")
    updater["s"].insert_at(0).option("first", "1")
    assert str(updater) == "[s]\nfirst = 1\nkey = v"


def test_builder_insert_past_end_no_trailing_newline():
    updater = ConfigUpdater().read_string("[s]\nkey = v")
    updater["s"].insert_at(10).option("new", "1").comment("note")
    assert str(updater) == "[s]\nkey = v\nnew = 1\n# note\n"


@pytest.mark.parametrize("idx", [-1, -2, -10])
def test_builder_chains_from_negative_index(idx):
    updater = ConfigUpdater().read_string("[s]\na = 1\nb = 2")
    updater["s"].insert_at(idx).option("new", "3").comment("note")

    lines = ["a = 1\n", "b = 2"]
    lines[idx:idx] = ["new = 3\n", "# note\n"]
    assert str(updater) == "[s]\n" + "".join(lines)


test6_cfg_out_overwritten = """
[section0]
key0 = 42
[section2]
key1 = 1
key2 = 2
"""


def test_set_item_section():
    updater = ConfigUpdater()
    sect_updater = ConfigUpdater()
    updater.read_string(test6_cfg_in)
    with pytest.raises(ValueError, match="must be of type Section"):
        updater["section"] = "newsection"
    sect_updater.read_string(test6_cfg_in)
    section = sect_updater["section0"]
    with pytest.raises(ValueError, match="does not equal section name"):
        updater["new_section"] = section
    section.name = "new_section"
    updater["new_section"] = section.detach()
    assert str(updater) == test6_cfg_out_new_sect
    # test overwriting an existing section
    updater.read_string(test6_cfg_in)
    sect_updater.read_string(test6_cfg_in)
    exist_section = sect_updater["section0"]
    exist_section["key0"] = 42
    updater["section0"] = exist_section.detach()
    assert str(updater) == test6_cfg_out_overwritten


def test_no_space_around_delim():
    updater = ConfigUpdater(space_around_delimiters=False)
    updater.read_string(test7_cfg_in)
    updater["section0"]["key0"] = 0
    del updater["section1"]
    assert str(updater) == "\n[section0]\nkey0=0\n\n"


def test_constructor(setup_cfg_path):
    updater = ConfigUpdater(delimiters=(":", "="))
    updater.read(setup_cfg_path)
    updater = ConfigUpdater(delimiters=(":", "="), allow_no_value=True)
    updater.read(setup_cfg_path)


test8_inline_prefixes = """
[section] # just a section
key = value  # just a value
"""


def test_inline_comments():
    updater = ConfigUpdater(inline_comment_prefixes="#")
    updater.read_string(test8_inline_prefixes)
    assert updater.has_section("section")
    assert updater["section"]["key"].value == "value"


@pytest.mark.parametrize(
    ("cfg", "inline_comment_prefixes"),
    [
        ("  # indented comment\n[section]\nkey = value\n", ("#",)),
        ("[section]\n  # indented comment\nkey = value\n", ("#",)),
        ("[section]\nkey = value\n  ; indented comment\nother = 1\n", ("#", ";")),
        ("[section]\n// inline-only prefix\nkey = value\n", ("//",)),
    ],
)
def test_lines_with_only_an_inline_comment_are_kept(cfg, inline_comment_prefixes):
    updater = ConfigUpdater(inline_comment_prefixes=inline_comment_prefixes)
    updater.read_string(cfg)
    assert str(updater) == cfg
    parser = ConfigParser(inline_comment_prefixes=inline_comment_prefixes)
    parser.read_string(cfg)
    assert updater.to_dict() == {s: dict(parser[s]) for s in parser.sections()}


test9_dup_section = """
[section]
key = value

[section]
key = value
"""


def test_duplicate_section_error():
    updater = ConfigUpdater()
    with pytest.raises(DuplicateSectionError):
        updater.read_string(test9_dup_section)


def test_missing_section_error():
    updater = ConfigUpdater()
    with pytest.raises(MissingSectionHeaderError):
        updater.read_string("key = value")


test10_dup_option = """
[section]
key = value
key = value
"""


def test_duplicate_option_error():
    updater = ConfigUpdater()
    with pytest.raises(DuplicateOptionError):
        updater.read_string(test10_dup_option)


@pytest.mark.parametrize(
    ("optionxform", "config"),
    [
        (str.lower, "[section]\nKey = 1\nkey = 2\n"),
        (lambda key: key.replace("_", ""), "[section]\nkey = 1\nk_e_y = 2\n"),
    ],
    ids=["default", "custom"],
)
def test_duplicate_option_error_after_optionxform(optionxform, config):
    # Like ConfigParser, options are duplicates if their transformed keys are equal
    match = "option 'key' in section 'section' already exists"
    parser = ConfigParser()
    parser.optionxform = optionxform
    with pytest.raises(DuplicateOptionError, match=match):
        parser.read_string(config)
    updater = ConfigUpdater()
    updater.optionxform = optionxform
    with pytest.raises(DuplicateOptionError, match=match):
        updater.read_string(config)

    # Keys that differ after optionxform are distinct options and keep their spelling
    updater = ConfigUpdater()
    updater.optionxform = str
    updater.read_string(config)
    assert len(updater["section"]) == 2
    assert str(updater) == config


test11_no_values = """
[section]
key
"""


def test_no_value():
    updater = ConfigUpdater(allow_no_value=True)
    updater.read_string(test11_no_values)
    assert updater["section"]["key"].value is None


@pytest.mark.parametrize(
    "cfg",
    [
        "[section]\nkey\n    # comment\nother = 1\n",
        "[section]\nkey\n# comment\n    # comment\n",
        "[section]\nkey\n\n    ; comment\n",
    ],
)
def test_no_value_followed_by_indented_comment(cfg):
    parser = ConfigParser(allow_no_value=True)
    parser.read_string(cfg)
    updater = ConfigUpdater(allow_no_value=True)
    updater.read_string(cfg)
    assert str(updater) == cfg
    assert updater["section"]["key"].value is None
    assert updater.to_dict() == {s: dict(parser[s]) for s in parser.sections()}


def test_no_value_continued_by_indented_line():
    updater = ConfigUpdater(allow_no_value=True)
    with pytest.raises(ParsingError, match=r"\[line +3\]"):
        updater.read_string("[section]\nkey\n    value\n")


def test_eq(setup_cfg_path):
    updater1 = ConfigUpdater()
    updater1.read(setup_cfg_path)
    updater2 = ConfigUpdater()
    updater2.read(setup_cfg_path)
    assert updater1 == updater2
    updater1.remove_section("metadata")
    assert updater1 != updater2
    assert updater1 != updater2["metadata"]
    assert updater2["metadata"] != updater2["metadata"]["author"]
    assert not updater1.remove_section("metadata")


test12_cfg_in = """
[section]
option = 42
"""


test12_cfg_out = """
[section]
option = 42
"""


def test_rename_option_key():
    updater = ConfigUpdater()
    updater.read_string(test12_cfg_in)
    updater["section"]["option"].key = "option"


def test_rename_multiline_option_key_issue_195():
    cfg = dedent(
        """\
        [testenv]
        setenv =
            TZ = UTC
            APP_ENV = test
        deps =
            pytest
            coverage
        """
    )
    updater = ConfigUpdater()
    updater.read_string(cfg)
    updater["testenv"]["setenv"].key = "set_env"
    updater["testenv"]["deps"].key = "dependencies"
    expected = cfg.replace("setenv =", "set_env =").replace("deps =", "dependencies =")
    assert str(updater) == expected
    updater.validate_format()
    parser = ConfigParser()
    parser.read_string(str(updater))
    assert parser.options("testenv") == ["set_env", "dependencies"]
    assert parser["testenv"]["set_env"] == "\nTZ = UTC\nAPP_ENV = test"
    assert updater["testenv"]["set_env"].value == parser["testenv"]["set_env"]


def test_rename_option_key_keeps_delimiter_spacing_issue_195():
    updater = ConfigUpdater()
    updater.read_string("[section]\nOption=42\n")
    option = updater["section"]["option"]
    option.key = "renamed"
    assert str(updater) == "[section]\nrenamed=42\n"
    assert option.key == "renamed"
    assert option.value == "42"
    option.value = "43"
    assert str(updater) == "[section]\nrenamed = 43\n"


test13_cfg_in = """
[section]
CAPITAL = 1
"""


def test_set_optionxform():
    updater = ConfigUpdater()
    updater.read_string(test13_cfg_in)
    assert updater["section"]["capital"].value == "1"
    assert callable(updater.optionxform)
    updater.optionxform = lambda x: x
    updater.read_string(test13_cfg_in)
    assert updater["section"]["CAPITAL"].value == "1"


test14_cfg_in = """
[section]
option2 = 2
option4 = 4
"""

test14_cfg_out = """
[section]
option0 = 0
option1 = 1
option2 = 2
option3 = 3
option4 = 4
"""


def test_insert_at():
    updater = ConfigUpdater()
    updater.read_string(test14_cfg_in)
    updater["section"].insert_at(0).option("option0", 0).option("option1", 1)
    updater["section"].insert_at(3).option("option3", 3)
    assert str(updater) == test14_cfg_out


def test_read_file_with_string():
    updater = ConfigUpdater()
    with pytest.raises(RuntimeError):
        updater.read_file("path/to/file.cfg")


test15_cfg_in = """
[section]
Option = 2
"""


def test_read_mixed_case_options():
    updater = ConfigUpdater()
    updater.read_string(test15_cfg_in)
    assert updater.has_option("section", "Option")
    assert updater.has_option("section", "option")
    assert updater["section"]["Option"].value == "2"
    assert updater["section"]["option"].value == "2"


test16_cfg_in = """
[section]
Option1 = 2
"""


test16_cfg_out = """
[section]
Option1 = 4
Option2 = 6
"""


def test_update_mixed_case_options():
    updater = ConfigUpdater()
    updater.read_string(test16_cfg_in)
    updater["section"]["option1"].value = "4"
    updater["section"]["Option2"] = "6"
    assert str(updater) == test16_cfg_out


test17_cfg_in = """
[section]
key1 = 1
"""


test17_cfg_out = """
[section]
key0 = 0
key1 = 1
key2 = 2
key3 = 3
"""


def test_add_before_then_add_after_option():
    updater = ConfigUpdater()
    updater.read_string(test17_cfg_in)
    updater["section"]["key1"].add_before.option("key0", "0")
    updater["section"]["key1"].add_after.option("key2", "2")
    updater["section"]["key2"].add_after.option("key3", "3")
    assert str(updater) == test17_cfg_out


test18_cfg_in = """
[section]
Key0 = 0
"""

test18_cfg_out = """
[section]
Key0 = 2
"""


def test_assure_no_duplicate_options():
    updater = ConfigUpdater()
    updater.read_string(test18_cfg_in)
    updater["section"]["KEY0"].value = "1"
    updater["section"]["keY0"] = "2"
    assert str(updater) == test18_cfg_out


test19_cfg_in = """
[section]
Key0 = 0
"""


def test_no_duplicate_blocks_with_blockbuilder():
    updater = ConfigUpdater()
    updater.read_string(test19_cfg_in)
    with pytest.raises(DuplicateOptionError):
        updater["section"]["Key0"].add_after.option("key0", "1")
    with pytest.raises(DuplicateSectionError):
        updater["section"].add_after.section("section")
    assert str(updater) == test19_cfg_in


# Taken from issue #14
test20_cfg_in = """
[flake8]
exclude =
  # Trash and cache:
  .git
  __pycache__
  .venv
  .eggs
  *.egg
  temp
  # Bad code that I write to test things:
  ex.py
new = value

per-file-ignores =
  # Disable imports in `__init__.py`:
  lambdas/__init__.py: WPS226, WPS413
  lambdas/contrib/mypy/lambdas_plugin.py: WPS437
  # There are multiple assert's in tests:
  tests/*.py: S101, WPS226, WPS432, WPS436, WPS450
  # We need to write tests to our private class:
  tests/test_math_expression/*.py: S101, WPS432, WPS450"""


def test_comments_in_multiline_options():
    updater = ConfigUpdater()
    updater.read_string(test20_cfg_in)
    per_file_ignores = updater["flake8"]["per-file-ignores"].value
    exp_val = (
        "\n# Disable imports in `__init__.py`:\nlambdas/__init__.py: WPS226, WPS413\n"
        "lambdas/contrib/mypy/lambdas_plugin.py: WPS437\n# There are multiple assert's"
        " in tests:\ntests/*.py: S101, WPS226, WPS432, WPS436, WPS450\n# We need to"
        " write tests to our private class:\ntests/test_math_expression/*.py: S101,"
        " WPS432, WPS450"
    )
    updater.validate_format()
    assert per_file_ignores == exp_val
    assert test20_cfg_in == str(updater)


test21_cfg_in = """
[main1]
key1 =
    a
    b

    c
    d
[main2]
key1 =
    a
    b

    c
    d

[main3]

[main4]
key1 =
    a
    b


    c
    d
key2 =
    # comment
    a
    b
    # comment


    c
    d
[main5]
key1 =
    a
    b

    c
    d

key2 = abcd
[main6]
"""


def test_empty_lines_in_values_support():
    updater = ConfigUpdater()
    updater.read_string(test21_cfg_in)
    parser = ConfigParser()
    parser.read_string(test21_cfg_in)
    assert updater["main1"]["key1"].value == parser["main1"]["key1"]
    assert updater["main2"]["key1"].value == parser["main2"]["key1"]
    assert updater["main4"]["key1"].value == parser["main4"]["key2"]

    # Make sure values are not being stored in "whitespace nodes"
    value = (x.strip() for x in updater["main1"]["key1"].value.splitlines())
    assert [v for v in value if v] == ["a", "b", "c", "d"]

    assert test21_cfg_in == str(updater)
    updater = ConfigUpdater(empty_lines_in_values=False)
    with pytest.raises(ParsingError):
        updater.read_string(test21_cfg_in)


test22_cfg_in = """
[section]
key1 = 1
# comment
key2 = 2

"""

test22_cfg_out = """
[section]
key1 = 1
key2 = 2
"""


def test_navigation_and_remove():
    updater = ConfigUpdater()
    updater.read_string(test22_cfg_in)
    section = updater["section"]
    key1 = section["key1"]
    assert key1 is updater["section"].first_block
    assert key1.previous_block is None
    assert isinstance(key1.next_block, Comment)
    key2 = key1.next_block.next_block
    assert key2.value == section["key2"].value
    assert isinstance(key2.next_block, Space)
    assert key2.next_block is section.last_block
    assert section.last_block.next_block is None
    key1.next_block.detach()
    key2.next_block.detach()
    assert str(updater) == test22_cfg_out


test23_cfg_in = """
[section1]
    # indented comment
a = 42
"""


def test_indented_comment():
    updater = ConfigUpdater()
    updater.read_string(test23_cfg_in)
    section = updater["section1"]
    assert isinstance(section.first_block, Comment)
    assert str(updater) == test23_cfg_in


@pytest.mark.parametrize(
    ("cfg", "options"),
    [
        # Raised DuplicateOptionError for the option "# see"
        ("[s]\n  # see: a\n  # see: b\na = 1\n[t]\n  # see: c\nb = 1\n", {}),
        # Made `b` a part of the value of `a`
        ("[s]\n    a = 1\n  # note\n    b = 1\n", {}),
        ("[s]\n  a = 1\n  # note\n    b = 1\n", {"empty_lines_in_values": False}),
        # Raised MissingSectionHeaderError
        ("  # note\n[s]\na = 1\n", {}),
        # Raised ParsingError
        ("[s]\n    // note\n    a = 1\n", {"comment_prefixes": ("//",)}),
        (
            "[s]\na\n    // note\nb = 1\n",
            {"allow_no_value": True, "comment_prefixes": ("//",)},
        ),
        # Made the comment and `b` a part of the value of `a`
        ("[s]\na =\n  # note\n  b = 1\n", {"empty_lines_in_values": False}),
        ("[s]\na = 1\n  # note\nb = 1\n", {"empty_lines_in_values": False}),
    ],
)
def test_indented_comment_like_configparser(cfg, options):
    parser = ConfigParser(**options)
    parser.read_string(cfg)
    updater = ConfigUpdater(**options).read_string(cfg)
    assert updater.to_dict() == {s: dict(parser[s]) for s in parser.sections()}
    assert str(updater) == cfg


def test_comment_ends_value_without_empty_lines_in_values():
    cfg = "[s]\na =\n  1\n  # note\n  2\n"
    for parser in (ConfigParser, ConfigUpdater):
        with pytest.raises(ParsingError, match=r"\[line +5\]"):
            parser(empty_lines_in_values=False).read_string(cfg)


test24_cfg_in = """
[sec1]
key1 = val1
key2 = val2

[sec2]
key1 = val1
key2 = val2
"""


def test_iter_consistency_with_configparser():
    parser = ConfigParser()
    parser.read_string(test24_cfg_in)
    updater = ConfigUpdater()
    updater.read_string(test24_cfg_in)
    # [1:] to drop 'DEFAULT' section
    assert list(parser)[1:] == list(updater)
    assert list(parser["sec1"]) == list(updater["sec1"])


def test_add_detached_section_option_objects():
    updater = ConfigUpdater()
    updater.read_string(test24_cfg_in)
    sec1 = updater["sec1"]
    sec2 = updater["sec2"]
    assert sec2.container is updater
    sec2.detach()
    assert not updater.has_section("sec2")
    assert not sec2.has_container()
    with pytest.raises(NotAttachedError):
        _ = sec2.container

    new_sec2 = Section("new-sec2")
    new_opt = Option(key="new-key", value="new-value")
    new_sec2.add_option(new_opt)
    with pytest.raises(AlreadyAttachedError):
        sec1.add_option(new_opt)
    updater.add_section(new_sec2)
    assert updater.has_section("new-sec2")
    assert updater["new-sec2"]["new-key"].value == "new-value"

    new_sec3 = Section("new-sec3")
    new_opt2 = Option(key="new-key", value="new-value")
    updater["new-sec3"] = new_sec3
    new_sec3["new-key"] = new_opt2


def test_transferring_blocks_between_elements():
    # Let's say a user have a big new section that it wants to insert in an existing
    # document. Instead of programmatically creating this new section using the builder
    # API, they might be tempted to parse this new section from template files.

    existing = """\
    [section0]
    option0 = 0
    """

    template1 = """\
    [section1]
    option1 = 1
    """

    template2 = """\
    [section2]
    option2 = 2
    # comment
    """

    target = ConfigUpdater()
    target.read_string(dedent(existing))

    source1 = ConfigUpdater()
    source1.read_string(dedent(template1))

    source2 = ConfigUpdater()
    source2.read_string(dedent(template2))

    target["section1"] = source1["section1"].detach()
    assert "section1" in target

    target["section1"].add_after.section(source2["section2"].detach())
    assert "section2" not in source1
    assert "section2" in target


def test_transfering_sections_and_manipulating_options():
    # This test case is similar to `test_transfering_sections_between_elements`,
    # but now we use the builder API in the options inside the transferred section.
    # We need to make sure that when a section is copied to a different tree,
    # the references inside the options are updated, so we don't end up adding blocks in
    # the original object.

    existing = """\
    [section0]
    option0 = 0
    """

    template1 = """\
    [section1]
    option1 = 1
    """

    target = ConfigUpdater()
    target.read_string(dedent(existing))

    source1 = ConfigUpdater()
    source1.read_string(dedent(template1))

    target["section1"] = source1["section1"].detach()
    assert "section1" in target

    target["section1"]["option1"].add_after.option("option2", "value")

    assert "option2" not in str(source1)
    assert "option2" in str(target)


def test_transfering_sections_and_manipulating_options_with_deepcopy():
    existing = """\
    [section0]
    option0 = 0
    """

    template1 = """\
    [section1]
    option1 = 1
    """

    template2 = """\
    [section2]
    option2 = 2
    # comment
    """

    target = ConfigUpdater()
    target.read_string(dedent(existing))

    source1 = ConfigUpdater()
    source1.read_string(dedent(template1))

    source2 = ConfigUpdater()
    source2.read_string(dedent(template2))

    target["section1"] = copy.deepcopy(source1["section1"])
    assert "section1" in target
    assert "section1" in source1

    target["section1"].add_after.section(copy.deepcopy(source2["section2"]))
    target["section2"]["option2"] = "value"
    assert "option2 = value" in str(target)
    assert "option2" not in str(source1)
    assert "value" not in str(source2)


def test_deepcopy():
    example = """\
    [options]
    testing =   # Add here test requirements (used by tox)
        sphinx  # required for system tests
        flake8  # required for system tests
    """
    updater = ConfigUpdater().read_string(dedent(example))
    clone = copy.deepcopy(updater)
    assert clone["options"].container is clone
    assert clone["options"]["testing"].container is not updater["options"]
    clone["options"]["testing"].detach()
    assert "testing" not in str(clone)
    assert "testing" in str(updater)
    clone.add_section("other")
    assert "other" in clone
    assert "other" not in updater
    assert str(updater) == dedent(example)


def test_section_comment():
    section = """\
    [section0] # section comment
    key = value
    """

    updater = ConfigUpdater()
    updater.read_string(dedent(section))

    updater["section0"].name = "section1"

    expected = """\
    [section1] # section comment
    key = value
    """
    assert str(updater) == dedent(expected)
    assert updater["section1"].raw_comment == " # section comment"

    updater["section1"].raw_comment = " # new comment"
    expected = """\
    [section1] # new comment
    key = value
    """
    assert str(updater) == dedent(expected)


def test_setitem_detached_option():
    existing = """\
    [section0]
    option0 = 0
    option1 = # No value
    """

    template1 = """\
    [section1]
    option1 = 1
    """

    target = ConfigUpdater()
    target.read_string(dedent(existing))

    source1 = ConfigUpdater()
    source1.read_string(dedent(template1))

    option1 = source1["section1"]["option1"].detach()
    target["section0"]["option1"] = option1
    assert target["section0"]["option1"].value == "1"


def test_comments_in_multiline_values():
    indented_case = """\
    [header]
    install_requires =
        importlib-metadata; python_version<"3.8"
        #Adding some comments here that are perfectly valid.
        some-other-dependency
    """
    unindented_case = """\
    [header]
    install_requires =
        importlib-metadata; python_version<"3.8"
    #Adding some comments here that are perfectly valid.
        some-other-dependency
    """
    error_case_if_no_value = """\
    [header]
    install_requires =
        importlib-metadata; python_version<"3.8"
    #Adding some comments here that are perfectly valid.
    some-other-dependency
    """
    parser = ConfigParser(allow_no_value=False)
    updater = ConfigUpdater(allow_no_value=False)

    parser.read_string(dedent(indented_case))
    updater.read_string(dedent(indented_case))
    assert str(updater) == dedent(indented_case)

    parser.read_string(dedent(unindented_case))
    updater.read_string(dedent(unindented_case))
    assert str(updater) == dedent(unindented_case)

    with pytest.raises(configparser.ParsingError):
        parser.read_string(dedent(error_case_if_no_value))
    with pytest.raises(ParsingError):
        updater.read_string(dedent(error_case_if_no_value))

    parser = ConfigParser(allow_no_value=True)
    updater = ConfigUpdater(allow_no_value=True)

    parser.read_string(dedent(indented_case))
    updater.read_string(dedent(indented_case))
    assert str(updater) == dedent(indented_case)

    parser.read_string(dedent(unindented_case))
    updater.read_string(dedent(unindented_case))
    assert str(updater) == dedent(unindented_case)

    parser.read_string(dedent(error_case_if_no_value))
    updater.read_string(dedent(error_case_if_no_value))
    assert str(updater) == dedent(error_case_if_no_value)


def test_blank_line_after_comment_in_multiline_value():
    cfg = dedent(
        """\
        [options]
        python_requires = >=3.11
        install_requires =
            requests

        # only needed for the command line

            click

        # not part of the value

        zip_safe = no
        """
    )
    updater = ConfigUpdater()
    updater.read_string(cfg)
    assert str(updater) == cfg
    options = updater["options"]
    # As without the blank line, the comment is kept in the value
    assert options["install_requires"].value == (
        "\nrequests\n\n# only needed for the command line\n\nclick"
    )

    # No line of the value is left behind for the option before
    del options["install_requires"]
    assert str(updater) == dedent(
        """\
        [options]
        python_requires = >=3.11

        # not part of the value

        zip_safe = no
        """
    )


@pytest.mark.parametrize("inline_comment_prefixes", [None, ("#",)])
def test_blank_line_after_indented_comment_in_multiline_value(inline_comment_prefixes):
    cfg = dedent(
        """\
        [options]
        python_requires = >=3.11
        install_requires =
            requests
            # only needed for the command line

            click
        zip_safe = no
        """
    )
    updater = ConfigUpdater(inline_comment_prefixes=inline_comment_prefixes)
    updater.read_string(cfg)
    assert str(updater) == cfg
    options = updater["options"]
    # The comment is kept in the value with and without inline comments
    assert options["install_requires"].value == (
        "\nrequests\n# only needed for the command line\n\nclick"
    )

    # No line of the value is left behind for the option before
    del options["install_requires"]
    assert str(updater) == "[options]\npython_requires = >=3.11\nzip_safe = no\n"


@pytest.mark.parametrize(
    "value",
    ["\n\tone\n\n\ttwo\n\tthree", "\n  one  \n\n  two  \n  three", "one\n\t\n\ttwo"],
)
def test_whitespace_in_multiline_value_after_blank_line(value):
    cfg = f"[section]\nkey = {value}\n"
    parser = ConfigParser()
    parser.read_string(cfg)
    updater = ConfigUpdater()
    updater.read_string(cfg)
    assert updater["section"]["key"].value == parser["section"]["key"]
    assert str(updater) == cfg


def test_modify_multiline_value():
    ml_value = """\
    [metadata]
    classifiers =
        Development Status :: 3 - Alpha
        #Development Status :: 4 - Beta
        #Development Status :: 5 - Production/Stable
        Programming Language :: Python :: 3 :: Only
        Programming Language :: Python :: 3
        Programming Language :: Python :: Implementation :: CPython
        Programming Language :: Python :: Implementation :: PyPy
        License :: OSI Approved :: MIT License
    """
    ml_value = dedent(ml_value)
    updater = ConfigUpdater()
    updater.read_string(ml_value)

    with pytest.raises(AssignMultilineValueError):
        updater["metadata"]["classifiers"].value += "License :: OSI Approved :: BSD"

    new_classifiers = updater["metadata"]["classifiers"].value.strip().split("\n")
    new_classifiers += ["Topic :: Utilities"]
    updater["metadata"]["classifiers"].set_values(new_classifiers)
    ml_value += "    Topic :: Utilities\n"
    assert str(updater) == ml_value

    updater["metadata"]["classifiers"].value = "new_value"
    updater["metadata"]["classifiers"].value += "_and_more"
    expected = """\
    [metadata]
    classifiers = new_value_and_more
    """
    assert str(updater) == dedent(expected)


def test_new_option_rejects_multi_line_value():
    original = "[section]\nexisting = 1"
    updater = ConfigUpdater()
    updater.read_string(original)
    section = updater["section"]
    existing = section["existing"]
    match = "multi-line value to <Option 'new'>"

    # Like assigning to an existing option, which raises already
    with pytest.raises(AssignMultilineValueError, match="<Option 'existing'>"):
        section["existing"] = "one\ntwo"
    with pytest.raises(AssignMultilineValueError, match=match):
        section["new"] = "one\ntwo"
    # Also with indented lines, which happened to give a valid file
    with pytest.raises(AssignMultilineValueError, match=match):
        section["new"] = "\n    one\n    two"
    with pytest.raises(AssignMultilineValueError, match=match):
        existing.add_after.option("new", "one\ntwo")
    with pytest.raises(AssignMultilineValueError, match=match):
        existing.add_before.option("new", "one\ntwo")
    with pytest.raises(AssignMultilineValueError, match=match):
        section.insert_at(0).option("new", "one\ntwo")
    assert str(updater) == original

    section.set("new", ["one", "two"])
    assert str(updater) == "[section]\nexisting = 1\nnew =\n    one\n    two\n"
    parser = ConfigParser()
    parser.read_string(str(updater))
    reread = ConfigUpdater()
    reread.read_string(str(updater))
    assert reread["section"]["new"].value == parser["section"]["new"] == "\none\ntwo"


def test_append_to_multi_line_value():
    cfg = """\
    [metadata]
    classifiers =
        Development Status :: 3 - Alpha
        #Development Status :: 4 - Beta
        #Development Status :: 5 - Production/Stable
        Programming Language :: Python :: 3 :: Only
        Programming Language :: Python :: 3
        Programming Language :: Python :: Implementation :: CPython
        Programming Language :: Python :: Implementation :: PyPy
        License :: OSI Approved :: MIT License
    """
    cfg = dedent(cfg)
    updater = ConfigUpdater()
    updater.read_string(cfg)
    updater["metadata"]["classifiers"].append("Topic :: Utilities")
    cfg += "    Topic :: Utilities\n"
    assert str(updater) == cfg


def test_append_to_comma_separated_value():
    cfg = """\
    [metadata]
    classifiers = terminal, developers
    """
    cfg = dedent(cfg)
    updater = ConfigUpdater()
    updater.read_string(cfg)
    option = updater["metadata"]["classifiers"]
    option.append("gui", separator=", ")

    cfg_out = """\
    [metadata]
    classifiers = terminal, developers, gui
    """
    cfg_out = dedent(cfg_out)
    assert str(updater) == cfg_out


def test_append_to_no_multi_line_value():
    cfg_in = """\
    [main]
    key = value1
    """
    cfg_out = """\
    [main]
    key =
        value1
        new_value
    """
    cfg_in, cfg_out = dedent(cfg_in), dedent(cfg_out)
    updater = ConfigUpdater()
    updater.read_string(cfg_in)
    updater["main"]["key"].append("new_value")

    target = ConfigUpdater()
    target.read_string(cfg_out)
    assert str(updater) == str(target)

    updater["main"]["key"].append("new_value2")
    cfg_out += "    new_value2\n"
    assert str(updater) == cfg_out


def test_as_list_multi_line():
    cfg = """\
    [metadata]
    no_value
    single_value = 1
    classifiers =
        Development Status :: 3 - Alpha
        #Development Status :: 4 - Beta
    """
    cfg = dedent(cfg)
    updater = ConfigUpdater(allow_no_value=True)
    updater.read_string(cfg)

    meta = updater["metadata"]
    assert meta["no_value"].as_list() == []
    assert meta["single_value"].as_list() == ["1"]
    assert meta["classifiers"].as_list() == [
        "Development Status :: 3 - Alpha",
        "#Development Status :: 4 - Beta",
    ]


def test_as_list_comma_separated():
    cfg = """\
    [metadata]
    classifiers = terminal, developers
    """
    cfg = dedent(cfg)
    updater = ConfigUpdater()
    updater.read_string(cfg)
    option = updater["metadata"]["classifiers"]
    assert option.as_list(",") == ["terminal", "developers"]


def test_indented_section():
    cfg = """\
    [section0]

        [section1]
            key = value
    """

    updater = ConfigUpdater()
    updater.read_string(dedent(cfg))

    assert str(updater) == dedent(cfg)


def test_section_without_end_of_line():
    cfg = """\
    [section]"""

    updater = ConfigUpdater()
    updater.read_string(dedent(cfg))

    assert str(updater) == dedent(cfg)


def test_set_values_for_existing_multiline_value():
    cfg_newline = """\
    [section]
    options =
        option1
        option2_typo
    """
    exp_cfg_newline = """\
    [section]
    options =
        option1
        option2
    """
    cfg_no_newline = """\
    [section]
    options = option1
              option2_typo
    """
    exp_cfg_no_newline = """\
    [section]
    options = option1
              option2
    """
    cfg_newline_comment = """\
    [section]
    options = # comment
        option1 # comment
        option2_typo
    """
    exp_cfg_newline_comment = """\
    [section]
    options =
        # comment
        option1 # comment
        option2
    """
    cfg_no_newline_comment = """\
    [section]
    options = option1 # comment
              option2_typo
    """
    exp_cfg_no_newline_comment = """\
    [section]
    options = option1 # comment
              option2
    """

    def test_no_change_but_option2_fixed(cfg, exp_cfg, prepend_newline):
        updater = ConfigUpdater()
        updater.read_string(dedent(cfg))
        options = updater["section"]["options"].as_list()
        options[-1] = "option2"  # fix typo
        updater["section"]["options"].set_values(
            options, prepend_newline=prepend_newline
        )

        assert str(updater) == dedent(exp_cfg)

    test_no_change_but_option2_fixed(cfg_newline, exp_cfg_newline, True)
    test_no_change_but_option2_fixed(cfg_no_newline, exp_cfg_no_newline, False)
    test_no_change_but_option2_fixed(cfg_newline_comment, exp_cfg_newline_comment, True)
    test_no_change_but_option2_fixed(
        cfg_no_newline_comment, exp_cfg_no_newline_comment, False
    )
    test_no_change_but_option2_fixed(cfg_newline, exp_cfg_no_newline, False)
    test_no_change_but_option2_fixed(cfg_no_newline, exp_cfg_newline, True)

    cfg_single_value_at_first = """\
    [section]
    options = option1
    """
    exp_cfg_single_value_at_first = """\
    [section]
    options =
        option1
        option2
    """
    updater = ConfigUpdater()
    updater.read_string(dedent(cfg_single_value_at_first))
    updater["section"]["options"].append("option2")
    assert str(updater) == dedent(exp_cfg_single_value_at_first)

    exp_cfg_no_newline_indent2 = """\
    [section]
    options = option1
      option2
    """
    updater = ConfigUpdater()
    updater.read_string(dedent(cfg_no_newline))
    options = updater["section"]["options"].as_list()
    options[-1] = "option2"  # fix typo
    updater["section"]["options"].set_values(
        options, prepend_newline=False, indent=2 * " "
    )
    assert str(updater) == dedent(exp_cfg_no_newline_indent2)


def test_parsing_of_brackets_in_section_names():
    cfg = """\
    [ ]
    [[]]
    [][]
    []#]#
    """
    cfg = dedent(cfg)
    updater = ConfigUpdater()
    updater.read_string(cfg)
    assert updater.sections() == [" ", "[]", "][", "]#"]


def test_parsing_of_brackets_in_section_names_comments():
    cfg = """\
    [section-A] # comment telling that this section is related to [section-B]
    foo = bar

    [section-B] ; comment telling that this section is related to [section-A]
    bar = foo
    """
    cfg = dedent(cfg)
    updater = ConfigUpdater(inline_comment_prefixes=("#", ";"))
    updater.read_string(cfg)
    assert updater.sections() == ["section-A", "section-B"]


@pytest.mark.parametrize("container_kind", ["document", "section"])
@pytest.mark.parametrize("block_kind", ["space", "comment"])
@pytest.mark.parametrize("operation", ["navigate", "detach", "before", "after"])
def test_edit_equal_blocks_by_identity(container_kind, block_kind, operation):
    updater = ConfigUpdater()
    if container_kind == "document":
        for name in ["a", "b", "c"]:
            updater.add_section(name)
        container = updater
    else:
        updater.read_string("[section]\na = 1\nb = 2\nc = 3\n")
        container = updater["section"]
    left, middle, right = (container[name] for name in ["a", "b", "c"])
    for anchor in [middle, right]:
        if block_kind == "space":
            anchor.add_before.space()
        else:
            anchor.add_before.comment("same comment")
    first, second = container.structure[1], container.structure[3]
    assert first is not second
    assert first == second

    if operation == "navigate":
        assert second.container_idx == 3
        assert second.previous_block is middle
        assert second.next_block is right
        expected = [left, first, middle, second, right]
    elif operation == "detach":
        assert second.detach() is second
        assert not second.has_container()
        expected = [left, first, middle, right]
    else:
        builder = second.add_before if operation == "before" else second.add_after
        builder.comment("marker")
        marker = next(b for b in container.structure if str(b) == "# marker\n")
        expected = [left, first, middle]
        expected += [marker, second] if operation == "before" else [second, marker]
        expected.append(right)

    assert len(container.structure) == len(expected)
    assert all(
        actual is wanted
        for actual, wanted in zip(container.structure, expected, strict=True)
    )
    assert all(block.container is container for block in container.structure)
    parser = ConfigParser()
    parser.read_string(str(updater))
    assert parser.sections() == updater.sections()


@pytest.mark.parametrize("block_type", [Space, Comment])
def test_container_idx_errors_for_missing_blocks(block_type):
    with pytest.raises(NotAttachedError):
        _ = block_type().container_idx
    with pytest.raises(ValueError, match="is not in the container"):
        _ = block_type(container=ConfigUpdater()).container_idx


def _message_under_python_OO(error, code):
    # ``python -OO`` strips docstrings, which the messages must not depend on
    script = (
        "import warnings, configupdater\n"
        "warnings.simplefilter('error')\n"
        "try:\n"
        f"    {code}\n"
        f"except configupdater.{error.__name__} as ex:\n"
        "    print(ex, end='')\n"
    )
    cmd = [sys.executable, "-OO", "-c", script]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize(
    "error", [NotAttachedError, AlreadyAttachedError, AssignMultilineValueError]
)
def test_error_messages_without_docstrings(error):
    code = f"raise configupdater.{error.__name__}(configupdater.Option('key'))"
    assert _message_under_python_OO(error, code) == str(error(Option("key")))


def test_none_value_disallowed_message_without_docstrings():
    with pytest.warns(NoneValueDisallowed) as record:
        NoneValueDisallowed.warn("key")
    code = "configupdater.NoneValueDisallowed.warn('key')"
    message = _message_under_python_OO(NoneValueDisallowed, code)
    assert message == str(record[0].message)


def test_replacing_with_attached_section_keeps_existing_section():
    updater = ConfigUpdater().read_string("[s]\nkey : original\n")
    source = ConfigUpdater().read_string("[s]\nkey = other\n")
    section = source["s"]
    original_section = updater["s"]
    original = str(updater)
    original_source = str(source)

    with pytest.raises(AlreadyAttachedError, match="already attached"):
        updater["s"] = section

    assert str(updater) == original
    assert str(source) == original_source
    assert updater["s"] is original_section
    assert original_section.container is updater
    assert section.container is source


def test_replacing_section_with_itself_keeps_parent():
    updater = ConfigUpdater().read_string("[s]\nkey : original\n")
    section = updater["s"]
    original = str(updater)

    updater["s"] = section

    assert str(updater) == original
    assert updater["s"] is section
    assert section.container is updater
    assert section.container_idx == 0


@pytest.mark.parametrize(
    "make_value",
    [
        pytest.param(lambda updater: updater["t"], id="same-document"),
        pytest.param(lambda updater: copy.deepcopy(updater["t"]), id="deepcopy"),
        pytest.param(lambda updater: Section("t"), id="detached-existing-name"),
        pytest.param(lambda updater: Section("x"), id="detached-new-name"),
    ],
)
def test_replacing_section_with_differently_named_section(make_value):
    # Without a name check, `updater["s"] = updater["t"]` put the same section twice
    # into the document (`[t]` twice, no `[s]`) and the deepcopy did the same by name
    cfg = "[s]\nk = 1\n[t]\nk = 2\n"
    updater = ConfigUpdater().read_string(cfg)
    blocks = list(updater.iter_blocks())
    value = make_value(updater)
    was_attached = any(block is value for block in blocks)

    with pytest.raises(ValueError, match=f"does not equal section name `{value.name}`"):
        updater["s"] = value

    assert str(updater) == cfg
    assert updater.sections() == ["s", "t"]
    assert len(updater.structure) == len(blocks)
    assert all(a is b for a, b in zip(updater.structure, blocks, strict=True))
    assert all(block.container is updater for block in blocks)
    assert value.has_container() is was_attached
    assert updater.validate_format()


def test_replacing_section_with_copy_of_another_section_like_configparser():
    # ConfigParser copies the options of `t` into `s`. A ConfigUpdater section can
    # only be in one place, so the equivalent is assigning a renamed deepcopy
    cfg = "[s]\nk = 1\n[t]\nk = 2\nx = 3\n"
    parser = ConfigParser()
    parser.read_string(cfg)
    parser["s"] = parser["t"]

    updater = ConfigUpdater().read_string(cfg)
    original_t = updater["t"]
    copied = copy.deepcopy(original_t)
    copied.name = "s"
    updater["s"] = copied

    assert updater.to_dict() == {s: dict(parser[s]) for s in parser.sections()}
    assert str(updater) == "[s]\nk = 2\nx = 3\n[t]\nk = 2\nx = 3\n"
    assert updater["s"] is copied
    assert updater["t"] is original_t
    assert copied.container is updater
    assert updater.validate_format()


@pytest.mark.parametrize("ending", ["", "\n", "\r\n"])
@pytest.mark.parametrize("suffix", ["", "b=keep\n", "# note\n", "\n", "[t]\nc=other\n"])
def test_replace_option_from_another_file(ending, suffix):
    source = ConfigUpdater().read_string("[s]\na=new" + ending)
    target = ConfigUpdater().read_string("[s]\na=old\n" + suffix)
    replacement = copy.deepcopy(source["s"]["a"])
    target["s"]["a"] = replacement

    output = StringIO()
    target.write(output)
    separator = "\n" if suffix and not ending else ""
    assert output.getvalue() == "[s]\na=new" + ending + separator + suffix
    assert str(replacement) == "a=new" + ending
    parser = ConfigParser()
    parser.read_string(output.getvalue())
    assert {s: dict(parser[s]) for s in parser.sections()} == target.to_dict()


@pytest.mark.parametrize("replace", [False, True])
def test_insert_section_from_file_without_trailing_newline(replace):
    source = ConfigUpdater().read_string("[s]\na=new")
    target = ConfigUpdater().read_string(
        ("[s]\na=old\n" if replace else "") + "[t]\nb=2\n"
    )
    section = source.pop("s")
    if replace:
        target["s"] = section
    else:
        target["t"].add_before.section(section)

    output = StringIO()
    target.write(output)
    assert output.getvalue() == "[s]\na=new\n[t]\nb=2\n"
    assert str(section) == "[s]\na=new"
    parser = ConfigParser()
    parser.read_string(output.getvalue())
    assert {s: dict(parser[s]) for s in parser.sections()} == target.to_dict()


def test_copy_keeps_inserted_line_ending_and_explicit_blank_line():
    updater = ConfigUpdater().read_string("[s]\na=1")
    updater["s"]["a"].add_after.space().option("b", "2")
    copied = copy.deepcopy(updater)
    assert isinstance(copied["s"]["a"].next_block, Space)
    assert str(copied) == "[s]\na=1\n\nb = 2\n"
