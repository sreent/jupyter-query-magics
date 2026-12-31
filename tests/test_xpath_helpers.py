"""Tests for XPath helper functions."""

import shutil

import pytest

from cellspell.spells.xpath import _format_xml


@pytest.mark.skipif(
    shutil.which("xmllint") is None,
    reason="xmllint not installed",
)
class TestFormatXml:
    def test_simple_element(self):
        result = _format_xml("<book><title>Test</title></book>")
        assert "<book>" in result
        assert "<title>Test</title>" in result

    def test_preserves_content(self):
        result = _format_xml("<a>hello</a>")
        assert "hello" in result

    def test_removes_wrapper(self):
        result = _format_xml("<a>1</a><b>2</b>")
        assert "<wrapper>" not in result
        assert "</wrapper>" not in result

    def test_removes_xml_declaration(self):
        result = _format_xml("<root><item>x</item></root>")
        assert "<?xml" not in result

    def test_invalid_xml_returns_original(self):
        original = "not xml at all <<<"
        result = _format_xml(original)
        assert result == original


from cellspell.spells.xpath import (  # noqa: E402
    _clean_xpath_error,
    _format_number,
    _is_empty_result,
    _parse_namespaces,
    _validation_verdict,
    _xpath_with_namespaces,
)


class TestValidationVerdict:
    def test_no_schema_success_is_well_formed_not_valid(self):
        assert _validation_verdict(0, "", schema_given=False) == "✓ Well-formed"

    def test_schema_success_is_valid(self):
        assert _validation_verdict(0, "f.xml validates", schema_given=True) == "✓ Valid"

    def test_parse_failure_is_not_well_formed(self):
        out = "f.xml:2: parser error : Opening and ending tag mismatch: a line 1 and b"
        assert _validation_verdict(1, out, schema_given=False) == "✗ Not well-formed:"

    def test_parse_failure_with_schema_is_still_not_well_formed(self):
        out = "f.xml:2: parser error : Opening and ending tag mismatch: a line 1 and b"
        assert _validation_verdict(1, out, schema_given=True) == "✗ Not well-formed:"

    def test_schema_failure_is_validation_failure(self):
        out = "f.xml:4: element IssueDate: Schemas validity error : ...\nf.xml fails to validate"
        assert _validation_verdict(3, out, schema_given=True) == "✗ Validation failed:"

    def test_unreadable_schema(self):
        out = "WXS schema s.xsd failed to compile"
        assert _validation_verdict(5, out, schema_given=True) == "✗ The schema could not be read:"

    def test_missing_file(self):
        out = 'warning: failed to load external entity "nope.xml"'
        assert _validation_verdict(1, out, schema_given=False) == "✗ Could not read the file:"


class TestXmllintMessages:
    def test_empty_set_is_a_result_not_an_error(self):
        assert _is_empty_result("XPath set is empty\n")
        assert not _is_empty_result("XPath error : Invalid expression")

    def test_error_without_xmllint_prefix_and_closing_line(self):
        msg = "XPath error : Undefined namespace prefix\nXPath evaluation failure\n"
        assert _clean_xpath_error(msg) == "Undefined namespace prefix"

    def test_error_keeps_the_pointer_lines(self):
        msg = "XPath error : Invalid expression\n//[\n  ^\nXPath evaluation failure"
        assert _clean_xpath_error(msg) == "Invalid expression\n//[\n  ^"


class TestFormatNumber:
    def test_whole_numbers_have_no_decimal_point(self):
        assert _format_number(4.0) == "4"
        assert _format_number(300.0) == "300"

    def test_six_significant_digits_like_xmllint(self):
        assert _format_number(300 / 7) == "42.8571"


class TestParseNamespaces:
    def test_pairs(self):
        assert _parse_namespaces(["a=urn:a", "b=http://b/x=y"]) == {"a": "urn:a", "b": "http://b/x=y"}

    def test_bad_value(self):
        with pytest.raises(ValueError):
            _parse_namespaces(["no-equals-sign"])


UBL_LIKE = """<?xml version="1.0"?>
<Invoice xmlns="urn:inv" xmlns:cbc="urn:cbc" xmlns:cac="urn:cac">
  <cbc:ID>INV-1</cbc:ID>
  <cac:InvoiceLine>
    <cbc:ID>1</cbc:ID>
    <cbc:LineExtensionAmount currencyID="SGD">180.00</cbc:LineExtensionAmount>
  </cac:InvoiceLine>
  <cac:InvoiceLine>
    <cbc:ID>2</cbc:ID>
    <cbc:LineExtensionAmount currencyID="SGD">120.00</cbc:LineExtensionAmount>
  </cac:InvoiceLine>
</Invoice>
"""

TEI_LIKE = """<castList xmlns="http://www.tei-c.org/ns/1.0">
  <castItem><role xml:id="hamlet">Hamlet</role></castItem>
  <castItem><role xml:id="ophelia">Ophelia</role><roleDesc>daughter of <name>Polonius</name></roleDesc></castItem>
</castList>
"""

NS = ["inv=urn:inv", "cbc=urn:cbc", "cac=urn:cac"]
TEI = ["tei=http://www.tei-c.org/ns/1.0"]


@pytest.fixture
def ubl(tmp_path):
    path = tmp_path / "ubl.xml"
    path.write_text(UBL_LIKE)
    return str(path)


@pytest.fixture
def tei(tmp_path):
    path = tmp_path / "tei.xml"
    path.write_text(TEI_LIKE)
    return str(path)


lxml = pytest.importorskip("lxml")


class TestXPathWithNamespaces:
    def test_text_nodes_one_per_line(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "//cac:InvoiceLine/cbc:ID/text()", NS)
        assert err is None
        assert out == "1\n2"

    def test_unprefixed_name_matches_nothing_in_a_default_namespace(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "/Invoice/cbc:ID/text()", NS)
        assert (out, err) == ("", None)

    def test_prefixed_root(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "/inv:Invoice/cbc:ID/text()", NS)
        assert out == "INV-1"

    def test_elements_print_without_inherited_declarations(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "//cac:InvoiceLine[1]", NS)
        assert err is None
        assert out.splitlines()[0] == "<cac:InvoiceLine>"
        assert "xmlns" not in out
        assert '<cbc:LineExtensionAmount currencyID="SGD">180.00</cbc:LineExtensionAmount>' in out

    def test_root_keeps_its_own_declarations(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "/inv:Invoice", NS, fmt=False)
        first_tag = out.split(">", 1)[0]
        assert 'xmlns="urn:inv"' in first_tag and 'xmlns:cbc="urn:cbc"' in first_tag

    def test_attributes_as_name_value(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "//cbc:LineExtensionAmount/@currencyID", NS)
        assert out == ' currencyID="SGD"\n currencyID="SGD"'

    def test_xml_id_attribute_keeps_its_prefix(self, tei):
        out, err = _xpath_with_namespaces(tei, "//tei:role/@xml:id", TEI)
        assert out == ' xml:id="hamlet"\n xml:id="ophelia"'

    def test_count_and_sum_like_xmllint(self, ubl):
        assert _xpath_with_namespaces(ubl, "count(//cac:InvoiceLine)", NS) == ("2", None)
        assert _xpath_with_namespaces(ubl, "sum(//cbc:LineExtensionAmount)", NS) == ("300", None)

    def test_boolean_and_string(self, ubl):
        assert _xpath_with_namespaces(ubl, "count(//cac:InvoiceLine) > 1", NS) == ("true", None)
        assert _xpath_with_namespaces(ubl, "string(/inv:Invoice/cbc:ID)", NS) == ("INV-1", None)

    def test_default_namespace_needs_a_prefix(self, tei):
        assert _xpath_with_namespaces(tei, "//castItem/role/text()", TEI) == ("", None)
        out, err = _xpath_with_namespaces(tei, "//tei:castItem/tei:role/text()", TEI)
        assert out == "Hamlet\nOphelia"

    def test_mixed_content_element(self, tei):
        out, err = _xpath_with_namespaces(tei, "//tei:roleDesc", TEI)
        assert out == "<roleDesc>daughter of <name>Polonius</name></roleDesc>"

    def test_unbound_prefix_is_an_error(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "//x:ID", NS)
        assert out is None and "Undefined namespace prefix" in err

    def test_bad_ns_value_is_an_error(self, ubl):
        out, err = _xpath_with_namespaces(ubl, "//cbc:ID", ["cbc"])
        assert out is None and "prefix=uri" in err
