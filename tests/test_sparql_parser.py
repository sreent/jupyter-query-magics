"""Tests for SPARQL formatting and parsing functions."""

import pytest

from types import SimpleNamespace

from cellspell.spells.sparql import (
    SPARQLMagics,
    _format_table,
    _guess_rdf_format,
    _loaded_line,
    _prefix_table,
    _query_prefixes,
    _shorten,
)

EX = "http://example.org/movie#"


class TestFormatTable:
    def test_empty_rows(self):
        assert _format_table(["a", "b"], []) == "(no results)"

    def test_single_row(self):
        result = _format_table(["name", "age"], [["Alice", "30"]])
        assert "name" in result
        assert "age" in result
        assert "Alice" in result
        assert "30" in result
        assert "(1 row)" in result

    def test_multiple_rows(self):
        result = _format_table(
            ["name", "age"],
            [["Alice", "30"], ["Bob", "25"]],
        )
        assert "Alice" in result
        assert "Bob" in result
        assert "(2 rows)" in result

    def test_column_alignment(self):
        result = _format_table(["x"], [["short"], ["a much longer value"]])
        lines = result.strip().split("\n")
        # Header is ljust-padded, separator uses dashes — same raw length
        assert len(lines[0]) == len(lines[1])

    def test_separator_format(self):
        result = _format_table(["a", "b"], [["1", "2"]])
        lines = result.strip().split("\n")
        assert "-+-" in lines[1]


class TestGuessRdfFormat:
    def test_turtle(self):
        assert _guess_rdf_format("data.ttl") == "turtle"

    def test_rdf_xml(self):
        assert _guess_rdf_format("data.rdf") == "xml"

    def test_owl(self):
        assert _guess_rdf_format("ontology.owl") == "xml"

    def test_n3(self):
        assert _guess_rdf_format("data.n3") == "n3"

    def test_ntriples(self):
        assert _guess_rdf_format("data.nt") == "nt"

    def test_jsonld(self):
        assert _guess_rdf_format("data.jsonld") == "json-ld"

    def test_trig(self):
        assert _guess_rdf_format("data.trig") == "trig"

    def test_nquads(self):
        assert _guess_rdf_format("data.nq") == "nquads"

    def test_unknown_defaults_to_turtle(self):
        assert _guess_rdf_format("data.xyz") == "turtle"

    def test_no_extension_defaults_to_turtle(self):
        assert _guess_rdf_format("datafile") == "turtle"

    def test_case_insensitive(self):
        assert _guess_rdf_format("data.TTL") == "turtle"
        assert _guess_rdf_format("data.RDF") == "xml"


class TestQueryPrefixes:
    def test_declared_prefixes_in_order(self):
        query = (
            "PREFIX ex: <http://example.org/movie#>\n"
            "prefix xsd: <http://www.w3.org/2001/XMLSchema#>\n"
            "SELECT ?s WHERE { ?s ?p ?o }"
        )
        assert _query_prefixes(query) == [
            ("ex", EX),
            ("xsd", "http://www.w3.org/2001/XMLSchema#"),
        ]

    def test_empty_prefix_name(self):
        assert _query_prefixes("PREFIX : <http://x.org/>\nASK {}") == [("", "http://x.org/")]

    def test_prefix_in_a_comment_is_skipped(self):
        query = "# PREFIX old: <http://old.org/>\nPREFIX ex: <http://example.org/movie#> # a note\nASK {}"
        assert _query_prefixes(query) == [("ex", EX)]

    def test_no_prefixes(self):
        assert _query_prefixes("SELECT * WHERE { ?s ?p ?o }") == []


class TestShorten:
    def test_uri_in_a_declared_namespace(self):
        table = _prefix_table([("ex", EX)])
        assert _shorten(EX + "film_tt1160419", table) == "ex:film_tt1160419"

    def test_uri_in_no_declared_namespace_stays_in_full(self):
        table = _prefix_table([("ex", EX)])
        assert _shorten("http://other.org/x", table) == "http://other.org/x"

    def test_name_that_is_not_a_local_name_stays_in_full(self):
        table = _prefix_table([("ex", EX)])
        assert _shorten(EX + "a/b", table) == EX + "a/b"
        assert _shorten(EX + "ends.", table) == EX + "ends."

    def test_longest_namespace_wins(self):
        table = _prefix_table([("org", "http://example.org/"), ("ex", EX)])
        assert _shorten(EX + "x", table) == "ex:x"
        assert _shorten("http://example.org/y", table) == "org:y"

    def test_query_prefix_comes_before_a_file_prefix(self):
        table = _prefix_table([("ex", "http://a.org/#")], [("ex", "http://b.org/#"), ("m", "http://c.org/#")])
        assert _shorten("http://a.org/#x", table) == "ex:x"
        assert _shorten("http://b.org/#x", table) == "http://b.org/#x"  # ex: means a.org here
        assert _shorten("http://c.org/#x", table) == "m:x"


class TestLoadedLine:
    def test_one_file(self):
        assert _loaded_line(["a.ttl"], [37], 37) == "✓ Loaded: a.ttl (37 triples)"

    def test_one_triple(self):
        assert _loaded_line(["a.ttl"], [1], 1) == "✓ Loaded: a.ttl (1 triple)"

    def test_merged_files(self):
        assert _loaded_line(["a.ttl", "b.ttl", "c.ttl"], [3, 2, 1], 5) == (
            "✓ Loaded: a.ttl (3 triples), b.ttl (2 triples) and c.ttl (1 triple): "
            "5 triples in the merged graph"
        )


A_TTL = '''@prefix ex: <http://example.org/movie#> .
ex:a a ex:Film ; ex:hasTitle "Dune" .
'''
B_TTL = '''@prefix ex: <http://example.org/movie#> .
ex:a a ex:Film .
ex:b a ex:Film ; ex:hasTitle "Barbie" .
'''
COUNT = "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"


@pytest.fixture
def magic(tmp_path, monkeypatch):
    pytest.importorskip("rdflib")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.ttl").write_text(A_TTL)
    (tmp_path / "b.ttl").write_text(B_TTL)
    return SPARQLMagics(shell=SimpleNamespace(user_ns={}))


class TestFileQueries:
    def test_a_file_query_sees_only_its_own_file(self, magic, capsys):
        magic.sparql("--file a.ttl", COUNT)
        magic.sparql("--file b.ttl", COUNT)
        assert magic.shell.user_ns["_sparql"] == [{"n": "3"}]
        assert "✓ Loaded: b.ttl (3 triples)" in capsys.readouterr().out

    def test_files_are_merged_and_a_shared_triple_counts_once(self, magic, capsys):
        magic.sparql("--files a.ttl,b.ttl", COUNT)
        assert magic.shell.user_ns["_sparql"] == [{"n": "4"}]
        assert (
            "✓ Loaded: a.ttl (2 triples) and b.ttl (3 triples): 4 triples in the merged graph"
            in capsys.readouterr().out
        )

    def test_an_unchanged_file_is_not_loaded_again(self, magic, capsys):
        magic.sparql("--file a.ttl", COUNT)
        capsys.readouterr()
        magic.sparql("--file a.ttl", COUNT)
        assert "Loaded" not in capsys.readouterr().out

    def test_a_changed_file_is_loaded_again(self, magic, capsys, tmp_path):
        magic.sparql("--file a.ttl", COUNT)
        (tmp_path / "a.ttl").write_text("@prefix ex: <http://example.org/movie#> .\nex:a a ex:Film .\n")
        magic.sparql("--file a.ttl", COUNT)
        assert "⟳ a.ttl changed on disk — reloading" in capsys.readouterr().out
        assert magic.shell.user_ns["_sparql"] == [{"n": "1"}]

    def test_uris_print_with_the_query_prefix_and_stay_in_full_in_sparql(self, magic, capsys):
        magic.sparql("--file a.ttl", "PREFIX ex: <http://example.org/movie#>\nSELECT ?film WHERE { ?film a ex:Film }")
        out = capsys.readouterr().out
        assert "ex:a" in out and EX + "a" not in out
        assert magic.shell.user_ns["_sparql"] == [{"film": EX + "a"}]

    def test_uris_print_with_a_prefix_the_file_declares(self, magic, capsys):
        magic.sparql("--file a.ttl", "SELECT ?film WHERE { ?film a ex:Film }")
        assert "ex:a" in capsys.readouterr().out

    def test_ask_prints_its_answer(self, magic, capsys):
        magic.sparql("--file a.ttl", "ASK { ?s ?p ?o }")
        assert "Result: True" in capsys.readouterr().out

    def test_construct_writes_the_query_prefixes(self, magic, capsys):
        magic.sparql(
            "--file a.ttl",
            "PREFIX ex: <http://example.org/movie#>\nCONSTRUCT { ?f ex:title ?t } WHERE { ?f ex:hasTitle ?t }",
        )
        out = capsys.readouterr().out
        assert 'ex:a ex:title "Dune" .' in out and "ns1:" not in out

    def test_a_missing_file_runs_no_query(self, magic, capsys):
        magic.sparql("--file nope.ttl", COUNT)
        assert capsys.readouterr().out.strip() == "Error: File not found: nope.ttl"
        assert "_sparql" not in magic.shell.user_ns

    def test_info_and_reset(self, magic, capsys):
        magic.sparql("", None)
        assert "No graph loaded." in capsys.readouterr().out
        magic.sparql("--files a.ttl,b.ttl", COUNT)
        capsys.readouterr()
        magic.sparql("", None)
        assert capsys.readouterr().out == "Graph: 4 triples\nFiles: a.ttl, b.ttl\n"
        magic.sparql("--reset", None)
        assert capsys.readouterr().out == "Graph cleared.\n"
        magic.sparql("", None)
        assert "No graph loaded." in capsys.readouterr().out
