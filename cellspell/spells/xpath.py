"""cellspell.spells.xpath — XPath magic powered by xmllint.

Usage:
    %load_ext cellspell.xpath    # Load only this spell
    %load_ext cellspell          # Or load all spells

Commands:
    %xpath                             Show xmllint version
    %xpath books.xml                   Check well-formedness
    %xpath --rng s.rng books.xml       Validate against RelaxNG
    %xpath --dtd s.dtd books.xml       Validate against DTD
    %xpath --xsd s.xsd books.xml       Validate against XSD

    %%xpath books.xml                  Query an XML file (formatted by default)
    %%xpath --no-format books.xml      Raw output (no pretty-print)
    %%xpath --html page.html           Parse as HTML
    %%xpath --ns dc=http://... f.xml   With namespace (evaluated with lxml)
"""

import re
import shutil
import subprocess
import textwrap
from pathlib import Path

from IPython.core.magic import Magics, line_cell_magic, magics_class

SCHEMA_OPTIONS = {"--dtd": "--dtdvalid", "--xsd": "--schema", "--rng": "--relaxng"}
XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"
NO_RESULTS = "(no results)"


def _check_xmllint():
    """Check if xmllint is available on the system."""
    if shutil.which("xmllint") is None:
        raise RuntimeError(
            "xmllint not found. Install it with:\n"
            "  Ubuntu/Debian: sudo apt-get install libxml2-utils\n"
            "  macOS:         brew install libxml2\n"
            "  Alpine:        apk add libxml2-utils\n"
            "  Colab:         !apt-get install -y libxml2-utils"
        )


def _run_xmllint(args, input_text=None):
    """Run xmllint with given arguments and return (stdout, stderr, returncode)."""
    result = subprocess.run(
        ["xmllint"] + args,
        input=input_text,
        capture_output=True,
        text=True,
    )
    return result.stdout, result.stderr, result.returncode


def _format_xml(xml_string):
    """Pretty-print an XML string using xmllint --format."""
    wrapped = xml_string.strip()
    if not wrapped.startswith("<?xml") and not wrapped.startswith("<root>"):
        wrapped = f"<wrapper>{wrapped}</wrapper>"

    stdout, stderr, rc = _run_xmllint(["--format", "-"], input_text=wrapped)
    if rc != 0:
        return xml_string

    lines = stdout.strip().split("\n")
    result_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("<?xml"):
            continue
        if stripped in ("<wrapper>", "</wrapper>"):
            continue
        result_lines.append(line)

    result = "\n".join(result_lines)
    return textwrap.dedent(result).strip()


def _validation_verdict(returncode, output, schema_given):
    """The first line `%xpath` prints for a check of a file.

    With no schema, xmllint only parses the file, so success means well-formed, not valid.
    A file that does not parse is not well-formed, whatever schema was given.
    """
    if returncode == 0:
        return "✓ Valid" if schema_given else "✓ Well-formed"
    if "failed to load" in output and "parser error" not in output:
        return "✗ Could not read the file:"
    if "parser error" in output or not schema_given:
        return "✗ Not well-formed:"
    if "failed to compile" in output:
        return "✗ The schema could not be read:"
    return "✗ Validation failed:"


def _is_empty_result(message):
    """xmllint --xpath exits with an error when nothing matches; that is a result, not an error."""
    return message.strip() == "XPath set is empty"


def _clean_xpath_error(message):
    """xmllint's XPath error, without its own "XPath error :" prefix and closing line."""
    lines = [line for line in message.strip().split("\n") if line.strip() != "XPath evaluation failure"]
    if lines:
        lines[0] = re.sub(r"^XPath error\s*:\s*", "", lines[0])
    return "\n".join(lines).strip()


def _format_number(value):
    """A number as xmllint --xpath prints it (C's %g: up to six significant digits)."""
    return format(value, "g")


def _parse_namespaces(specs):
    """{"prefix": "uri"} from --ns values of the form prefix=uri."""
    namespaces = {}
    for spec in specs:
        prefix, sep, uri = spec.partition("=")
        if not sep or not prefix or not uri:
            raise ValueError(f"--ns expects prefix=uri, got: {spec}")
        namespaces[prefix] = uri
    return namespaces


def _attribute_name(attribute, namespaces):
    """An attribute's name as written in XML: xml:id, not {http://www.w3.org/XML/1998/namespace}id."""
    name = attribute.attrname
    if not name.startswith("{"):
        return name
    uri, local = name[1:].split("}", 1)
    if uri == XML_NAMESPACE:
        return f"xml:{local}"
    parent = attribute.getparent()
    in_scope = dict(parent.nsmap) if parent is not None else {}
    in_scope.update(namespaces)
    prefix = next((p for p, u in in_scope.items() if u == uri and p), None)
    return f"{prefix}:{local}" if prefix else local


def _own_namespaces(element):
    """The namespace declarations written on this element in the file, not inherited ones."""
    parent = element.getparent()
    inherited = parent.nsmap if parent is not None else {}
    return {p: u for p, u in element.nsmap.items() if inherited.get(p) != u}


def _serialize_element(element, fmt):
    """An element as xmllint --xpath prints it: without the namespace declarations it inherits."""
    from lxml import etree

    if fmt:
        parser = etree.XMLParser(remove_blank_text=True)
        copy = etree.fromstring(etree.tostring(element, with_tail=False), parser)
        text = etree.tostring(copy, pretty_print=True, encoding="unicode").strip()
    else:
        text = etree.tostring(element, with_tail=False, encoding="unicode").strip()
    if isinstance(element.tag, str):  # an element, not a comment or processing instruction
        own = _own_namespaces(element)
        end = text.index(">")

        def keep(match):
            prefix = match.group(1) or None
            return match.group(0) if own.get(prefix) == match.group(2) else ""

        start_tag = re.sub(r'\s+xmlns(?::([\w.-]+))?="([^"]*)"', keep, text[:end])
        text = start_tag + text[end:]
    return text


def _xpath_with_namespaces(xml_file, expression, namespace_specs, html_mode=False, fmt=True):
    """Evaluate an XPath expression with prefixes bound, using lxml.

    xmllint --xpath cannot bind prefixes, and its interactive shell prints a debugging dump rather
    than the nodes, so namespaced queries are evaluated here. The result is printed as
    xmllint --xpath prints results: elements as XML, text one node per line, attributes as
    name="value", numbers like %g, booleans as true or false.

    Returns (text, error); one of them is None. An empty node-set gives "".
    """
    try:
        from lxml import etree
    except ImportError:
        return None, "--ns needs lxml. Install it with: pip install lxml"

    try:
        namespaces = _parse_namespaces(namespace_specs)
    except ValueError as e:
        return None, str(e)

    parser = etree.HTMLParser() if html_mode else etree.XMLParser()
    try:
        tree = etree.parse(xml_file, parser)
    except (OSError, etree.XMLSyntaxError) as e:
        return None, str(e)

    try:
        result = tree.xpath(expression, namespaces=namespaces)
    except etree.XPathError as e:
        return None, str(e)

    if isinstance(result, bool):
        return ("true" if result else "false"), None
    if isinstance(result, float):
        return _format_number(result), None
    if isinstance(result, str):
        return str(result), None

    lines = []
    for item in result:
        if isinstance(item, etree._Element):
            lines.append(_serialize_element(item, fmt))
        elif getattr(item, "is_attribute", False):
            lines.append(f' {_attribute_name(item, namespaces)}="{item}"')
        elif isinstance(item, etree._ElementTree):
            lines.append(_serialize_element(item.getroot(), fmt))
        elif isinstance(item, tuple) and len(item) == 2:  # a namespace node: (prefix, uri)
            prefix, uri = item
            lines.append(f' xmlns:{prefix}="{uri}"' if prefix else f' xmlns="{uri}"')
        else:
            lines.append(str(item))
    return "\n".join(lines), None


@magics_class
class XPathMagics(Magics):
    """Jupyter magics for running XPath queries via xmllint."""

    def _show_info(self):
        """Show xmllint version."""
        _, stderr, _ = _run_xmllint(["--version"])
        version = stderr.strip()
        print(f"xmllint: {version}")

    def _validate(self, parts):
        """Check an XML file: well-formed with no schema given, valid against a schema otherwise.

        Usage:
            %xpath file.xml
            %xpath --dtd schema.dtd file.xml
            %xpath --xsd schema.xsd file.xml
            %xpath --rng schema.rng file.xml
        """
        args = ["--noout"]
        schema_given = False
        i = 0
        while i < len(parts):
            if parts[i] in SCHEMA_OPTIONS and i + 1 < len(parts):
                args.extend([SCHEMA_OPTIONS[parts[i]], parts[i + 1]])
                schema_given = True
                i += 2
            else:
                args.append(parts[i])
                i += 1

        stdout, stderr, rc = _run_xmllint(args)
        output = (stdout + stderr).strip()

        print(_validation_verdict(rc, output, schema_given))
        if output:
            print(output)

    @line_cell_magic
    def xpath(self, line, cell=None):
        """Run XPath queries or validate XML files.

        Line magic (%xpath):
            %xpath                             Show xmllint version
            %xpath file.xml                    Check well-formedness
            %xpath --rng schema.rng file.xml   Validate against RelaxNG
            %xpath --dtd schema.dtd file.xml   Validate against DTD
            %xpath --xsd schema.xsd file.xml   Validate against XSD

        Cell magic (%%xpath):
            %%xpath file.xml
            <xpath expression>
        """
        _check_xmllint()
        line = line.strip()

        # Line magic: %xpath
        if cell is None:
            if not line:
                self._show_info()
                return
            parts = line.split()
            self._validate(parts)
            return

        # Cell magic: %%xpath
        parts = line.split()
        fmt = True
        html_mode = False
        namespaces = []
        xml_file = None

        i = 0
        while i < len(parts):
            if parts[i] == "--format":
                fmt = True
                i += 1
            elif parts[i] == "--no-format":
                fmt = False
                i += 1
            elif parts[i] == "--html":
                html_mode = True
                i += 1
            elif parts[i] == "--ns" and i + 1 < len(parts):
                namespaces.append(parts[i + 1])
                i += 2
            elif not parts[i].startswith("--"):
                xml_file = parts[i]
                i += 1
            else:
                print(f"Unknown option: {parts[i]}")
                return

        if xml_file is None:
            print("Error: No XML file specified. Usage: %%xpath <filename>")
            return

        if not Path(xml_file).exists():
            print(f"Error: File not found: {xml_file}")
            return

        xpath_expr = cell.strip()
        if not xpath_expr:
            print("Error: No XPath expression provided.")
            return

        if namespaces:
            output, error = _xpath_with_namespaces(xml_file, xpath_expr, namespaces, html_mode, fmt)
            if error is not None:
                print(f"XPath error: {error}")
                return
        else:
            cmd_args = ["--html"] if html_mode else []
            cmd_args.extend(["--xpath", xpath_expr, xml_file])
            stdout, stderr, rc = _run_xmllint(cmd_args)

            if rc != 0:
                error_msg = stderr.strip() or stdout.strip()
                if not _is_empty_result(error_msg):
                    print(f"XPath error: {_clean_xpath_error(error_msg)}")
                    return
                output = ""
            else:
                output = stdout

            if fmt and output.strip().startswith("<"):
                output = _format_xml(output)

        if not output or not output.strip():
            self.shell.user_ns["_xpath"] = ""
            print(NO_RESULTS)
            return

        self.shell.user_ns["_xpath"] = output.strip()
        print(output)


def load_ipython_extension(ipython):
    """Load the XPath spell.

    Usage: %load_ext cellspell.xpath
    """
    ipython.register_magics(XPathMagics)
    print("✓ xpath spell loaded — %xpath, %%xpath")


def unload_ipython_extension(ipython):
    """Unload the XPath spell."""
    pass
