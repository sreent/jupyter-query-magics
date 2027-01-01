"""cellspell.spells.sparql — SPARQL magic powered by RDFLib and HTTP.

Usage:
    %load_ext cellspell.sparql    # Load only this spell
    %load_ext cellspell           # Or load all spells

Commands:
    %sparql                                       Show the graph the last query ran on
    %sparql --reset                                Forget the loaded graphs
    %%sparql --file data.ttl                       Query one RDF file (via rdflib)
    %%sparql --files a.ttl,b.ttl                   Query several RDF files, merged into one graph
    %%sparql --endpoint https://host/sparql         Query SPARQL endpoint

A file query runs on the files its cell names and on nothing else: a file that
an earlier cell loaded is not in the graph unless this cell names it too.
Results write a URI with a prefix where the query declares one for its
namespace (PREFIX ex: <http://example.org/movie#> prints ex:film_1) or, in a
file query, where the file does. The values kept in ``_sparql`` stay in full.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from IPython.core.magic import Magics, line_cell_magic, magics_class


def _check_rdflib():
    """Check if rdflib is available (needed only for file-based graphs)."""
    try:
        import rdflib  # noqa: F401

        return rdflib
    except ImportError:
        raise RuntimeError(
            "rdflib not found. Install it with:\n"
            "  pip install rdflib\n"
            "  pip install cellspell[sparql]"
        )


def _guess_rdf_format(filename):
    """Guess the RDF serialization format from file extension."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return {
        "ttl": "turtle",
        "turtle": "turtle",
        "n3": "n3",
        "nt": "nt",
        "ntriples": "nt",
        "rdf": "xml",
        "xml": "xml",
        "owl": "xml",
        "jsonld": "json-ld",
        "json": "json-ld",
        "trig": "trig",
        "nq": "nquads",
    }.get(ext, "turtle")


# A query's strings, IRIs and comments: a '#' inside an IRI or a string does not
# start a comment, and a PREFIX inside a comment is not a declaration.
_QUERY_TOKEN = re.compile(
    r'"""[\s\S]*?"""'
    r"|'''[\s\S]*?'''"
    r'|"(?:[^"\\\n]|\\.)*"'
    r"|'(?:[^'\\\n]|\\.)*'"
    r'|<[^<>"{}|^`\\\s]*>'
    r"|#[^\n]*"
)
_PREFIX_DECL = re.compile(
    r'\bPREFIX\s+([A-Za-z][\w.-]*)?:\s*<([^<>"{}|^`\\\s]*)>', re.IGNORECASE
)
# What may follow the prefix: letters, digits, '_', '-' and '.', neither
# starting with '-' or '.' nor ending with '.' (SPARQL's PN_LOCAL, simplified).
_LOCAL_NAME = re.compile(r"(?:\w(?:[\w.-]*[\w-])?)?")


def _query_prefixes(query):
    """The prefixes a query declares, in order, as (prefix, namespace) pairs."""
    text = _QUERY_TOKEN.sub(
        lambda m: " " if m.group(0).startswith("#") else m.group(0), query
    )
    return _PREFIX_DECL.findall(text)


def _prefix_table(query_prefixes, file_prefixes=()):
    """(namespace, prefix) pairs to write URIs with, the longest namespace first.

    The query's prefixes come first, the last declaration of a name counting.
    A file's prefix is used only where the query does not declare that name.
    """
    by_name = dict(query_prefixes)
    for name, ns in file_prefixes:
        by_name.setdefault(str(name), str(ns))
    by_namespace = {}
    for name, ns in by_name.items():
        if ns:
            by_namespace.setdefault(str(ns), str(name))
    return sorted(by_namespace.items(), key=lambda item: -len(item[0]))


def _shorten(uri, table):
    """Write a URI as prefix:name when a namespace in the table starts it."""
    for ns, name in table:
        if uri.startswith(ns) and _LOCAL_NAME.fullmatch(uri[len(ns):]):
            return f"{name}:{uri[len(ns):]}"
    return uri


def _loaded_line(files, counts, total):
    """The line printed when a cell's files are loaded."""

    def triples(n):
        return f"{n} triple{'s' if n != 1 else ''}"

    parts = [f"{f} ({triples(n)})" for f, n in zip(files, counts)]
    if len(parts) == 1:
        return f"✓ Loaded: {parts[0]}"
    listed = ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"✓ Loaded: {listed}: {triples(total)} in the merged graph"


def _stamp(path):
    """What changes when a file is written again: its modification time and size."""
    st = Path(path).stat()
    return (st.st_mtime_ns, st.st_size)


def _graph_with_own_prefixes(rdflib):
    """A graph that binds only the prefixes its data declares."""
    try:
        return rdflib.Graph(bind_namespaces="none")
    except TypeError:  # rdflib before 6.2 has no bind_namespaces
        return rdflib.Graph()


def _format_table(keys, str_rows):
    """Format rows as an aligned text table with header."""
    if not str_rows:
        return "(no results)"

    col_widths = [len(k) for k in keys]
    for row in str_rows:
        for i, val in enumerate(row):
            col_widths[i] = max(col_widths[i], len(val))

    header = " | ".join(k.ljust(col_widths[i]) for i, k in enumerate(keys))
    separator = "-+-".join("-" * w for w in col_widths)

    lines = [header, separator]
    for row in str_rows:
        lines.append(" | ".join(val.ljust(col_widths[i]) for i, val in enumerate(row)))

    lines.append(f"\n({len(str_rows)} row{'s' if len(str_rows) != 1 else ''})")
    return "\n".join(lines)


def _query_remote_endpoint(endpoint, query):
    """Send a SPARQL query to an HTTP endpoint and return (formatted_output, raw_data).

    The output writes a URI with a prefix that the query declares; raw_data keeps
    every value in full.
    """
    data = urllib.parse.urlencode({"query": query}).encode("utf-8")
    headers = {
        "Accept": "application/sparql-results+json, application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "cellspell/0.1 (Jupyter SPARQL magic)",
    }

    req = urllib.request.Request(endpoint, data=data, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {e.code} from endpoint:\n{error_body}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Cannot reach endpoint: {e.reason}")

    try:
        result = json.loads(body)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Invalid JSON response from endpoint: {e}")

    if "results" in result and "bindings" in result["results"]:
        keys = result["head"]["vars"]
        bindings = result["results"]["bindings"]

        if not bindings:
            return "(no results)", []

        table = _prefix_table(_query_prefixes(query))
        full_rows, str_rows = [], []
        for binding in bindings:
            full, shown = [], []
            for k in keys:
                cell = binding.get(k, {})
                value = cell.get("value", "")
                full.append(value)
                shown.append(_shorten(value, table) if cell.get("type") == "uri" else value)
            full_rows.append(full)
            str_rows.append(shown)

        raw_data = [dict(zip(keys, row)) for row in full_rows]
        return _format_table(keys, str_rows), raw_data
    elif "boolean" in result:
        return f"Result: {result['boolean']}", result["boolean"]
    else:
        return body, None


@magics_class
class SPARQLMagics(Magics):
    """Jupyter magics for running SPARQL queries."""

    def __init__(self, shell=None, **kwargs):
        super().__init__(shell=shell, **kwargs)
        # (files, formats) -> (the files' stamps, their graph, the prefixes they declare)
        self._graphs = {}
        # (files, graph) that the last file query ran on, for %sparql
        self._current = None

    def _show_info(self):
        """Show the graph that the last file query ran on."""
        if self._current is None:
            print("No graph loaded.")
            print("Use: %%sparql --file data.ttl")
            return
        files, graph = self._current
        print(f"Graph: {len(graph)} triples")
        print(f"Files: {', '.join(files)}")

    def _reset(self):
        """Forget every loaded graph."""
        self._graphs = {}
        self._current = None
        print("Graph cleared.")

    @line_cell_magic
    def sparql(self, line, cell=None):
        """Run a SPARQL query or show graph info.

        Line magic (%sparql):
            %sparql                Show the graph the last query ran on
            %sparql --reset        Forget the loaded graphs

        Cell magic (%%sparql):
            %%sparql --file data.ttl                   Query one RDF file (rdflib)
            %%sparql --files a.ttl,b.ttl               Query several files, merged into one graph
            %%sparql --endpoint https://host/sparql     Query SPARQL endpoint

        A file query runs on the files the cell names and on nothing else.
        """
        line = line.strip()

        # Line magic: %sparql
        if cell is None:
            if not line:
                self._show_info()
                return
            if line == "--reset":
                self._reset()
                return
            print(
                "Usage: %sparql              (show the graph the last query ran on)\n"
                "       %sparql --reset      (forget the loaded graphs)"
            )
            return

        # Cell magic: %%sparql
        parts = line.split()
        endpoint = None
        rdf_file = None
        rdf_files = None
        rdf_format = None

        i = 0
        while i < len(parts):
            if parts[i] in ("--endpoint", "-e") and i + 1 < len(parts):
                endpoint = parts[i + 1]
                i += 2
            elif parts[i] in ("--file", "-f") and i + 1 < len(parts):
                rdf_file = parts[i + 1]
                i += 2
            elif parts[i] == "--files" and i + 1 < len(parts):
                rdf_files = [f.strip() for f in parts[i + 1].split(",") if f.strip()]
                i += 2
            elif parts[i] == "--format" and i + 1 < len(parts):
                rdf_format = parts[i + 1]
                i += 2
            else:
                print(f"Unknown option: {parts[i]}")
                return

        query = cell.strip()
        if not query:
            print("Error: No SPARQL query provided.")
            return

        # Check for conflicting options
        file_opts = sum(1 for x in [rdf_file, rdf_files] if x)
        if file_opts > 1:
            print("Error: Cannot use --file and --files together. Use --files for multiple files.")
            return
        if (rdf_file or rdf_files) and endpoint:
            print("Error: Cannot use --file/--files and --endpoint together.")
            return

        if rdf_files or rdf_file:
            loaded = self._load_files(rdf_files or [rdf_file], rdf_format)
            if loaded is not None:
                graph, file_prefixes = loaded
                self._query_graph(graph, query, file_prefixes)
        elif endpoint:
            self._query_endpoint(endpoint, query)
        else:
            print(
                "Error: Specify --file, --files, or --endpoint.\n"
                "Use: %%sparql --file data.ttl            (query single RDF file)\n"
                "     %%sparql --files a.ttl,b.ttl        (query multiple RDF files)\n"
                "  or: %%sparql --endpoint <url>           (query SPARQL endpoint)"
            )

    def _load_files(self, files, rdf_format=None):
        """The graph of exactly these files, parsed again only when one of them changes.

        Returns (graph, the prefixes the files declare), or None when a file is
        missing or cannot be parsed.
        """
        rdflib = _check_rdflib()
        missing = [f for f in files if not Path(f).exists()]
        for f in missing:
            print(f"Error: File not found: {f}")
        if missing:
            return None

        formats = tuple(rdf_format or _guess_rdf_format(f) for f in files)
        key = (tuple(files), formats)
        stamps = tuple(_stamp(f) for f in files)
        cached = self._graphs.get(key)
        if cached is not None and cached[0] == stamps:
            graph, file_prefixes = cached[1], cached[2]
        else:
            if cached is not None:
                for f, before, now in zip(files, cached[0], stamps):
                    if before != now:
                        print(f"⟳ {f} changed on disk — reloading")
            graph, file_prefixes, counts = rdflib.Graph(), [], []
            for f, fmt in zip(files, formats):
                own = _graph_with_own_prefixes(rdflib)
                try:
                    own.parse(f, format=fmt)
                    # Parsed into the query's graph too, as before, so that a
                    # query may use a prefix the file declares without PREFIX.
                    graph.parse(f, format=fmt)
                except Exception as e:
                    print(f"Error loading {f}: {e}")
                    return None
                counts.append(len(own))
                file_prefixes.extend((str(name), str(ns)) for name, ns in own.namespaces())
            self._graphs[key] = (stamps, graph, file_prefixes)
            print(_loaded_line(files, counts, len(graph)))
        self._current = (list(files), graph)
        return graph, file_prefixes

    def _query_graph(self, graph, query, file_prefixes=()):
        """Run a query on a loaded graph and print its result."""
        from rdflib.term import URIRef

        try:
            results = graph.query(query)
        except Exception as e:
            print(f"SPARQL error: {e}")
            return

        table = _prefix_table(_query_prefixes(query), file_prefixes)
        kind = getattr(results, "type", None)
        if kind == "SELECT":
            keys = [str(v) for v in results.vars]
            rows = list(results)
            full = [["" if v is None else str(v) for v in row] for row in rows]
            shown = [
                [_shorten(str(v), table) if isinstance(v, URIRef) else ("" if v is None else str(v))
                 for v in row]
                for row in rows
            ]
            self.shell.user_ns["_sparql"] = [dict(zip(keys, row)) for row in full]
            print(_format_table(keys, shown))
        elif kind == "ASK":
            print(f"Result: {results.askAnswer}")
        elif kind in ("CONSTRUCT", "DESCRIBE"):
            out = results.graph
            if out is None or len(out) == 0:
                print("(no results)")
                return
            for ns, name in table:
                out.bind(name, ns, override=True, replace=True)
            print(out.serialize(format="turtle"))
        else:
            for row in results:
                print(row)

    def _query_endpoint(self, endpoint, query):
        """Execute SPARQL against an HTTP SPARQL endpoint."""
        try:
            output, data = _query_remote_endpoint(endpoint, query)
            if data is not None:
                self.shell.user_ns["_sparql"] = data
            print(output)
        except RuntimeError as e:
            print(f"SPARQL error: {e}")
        except Exception as e:
            print(f"SPARQL error: {e}")


def load_ipython_extension(ipython):
    """Load the SPARQL spell.

    Usage: %load_ext cellspell.sparql
    """
    ipython.register_magics(SPARQLMagics)
    print("✓ sparql spell loaded — %sparql, %%sparql")


def unload_ipython_extension(ipython):
    """Unload the SPARQL spell."""
    pass
