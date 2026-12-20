"""Testes de compatibilidade, grafo, looks e Gap Analyzer. Não usam banco nem rede."""

from app.services.wardrobe_graph import (
    WardrobeGraph,
    analyze_gaps,
    compute_edge,
    count_outfits,
    generate_outfits,
    piece_from_names,
)
from app.services.wardrobe_graph.compatibility import roles_compatible
from app.services.wardrobe_graph.domain import GraphPiece
from app.services.wardrobe_graph.graph_engine import DEFAULT_ARCHETYPES, degree_centrality


def P(
    pid, item_type, colors=("white",), formality="casual", seasons=("all-season",), pattern="solid"
):
    return piece_from_names(
        pid, item_type, colors, formality=formality, seasons=seasons, pattern=pattern
    )


def codes(edge):
    return {r.code for r in edge.reasons}


class TestRoles:
    def test_same_role_never_combines(self):
        assert not roles_compatible(P("a", "jeans"), P("b", "pants"))
        assert not roles_compatible(P("a", "sneakers"), P("b", "boots"))
        assert not roles_compatible(P("a", "t-shirt"), P("b", "shirt"))

    def test_sweater_goes_over_a_plain_top_but_not_over_another_sweater(self):
        assert roles_compatible(P("a", "sweater"), P("b", "shirt"))
        assert not roles_compatible(P("a", "sweater"), P("b", "sweatshirt"))

    def test_dress_excludes_separates_and_suits(self):
        dress = P("d", "dress")
        for other in ("shirt", "jeans", "suit", "jumpsuit"):
            assert not roles_compatible(dress, P("x", other))
        assert roles_compatible(dress, P("x", "sneakers"))
        assert roles_compatible(dress, P("x", "jacket"))

    def test_suit_replaces_the_bottom_but_takes_a_shirt(self):
        assert not roles_compatible(P("s", "suit"), P("x", "jeans"))
        assert roles_compatible(P("s", "suit"), P("x", "shirt"))

    def test_two_accessories_combine_unless_same_type(self):
        assert roles_compatible(P("a", "belt"), P("b", "watch"))
        assert not roles_compatible(P("a", "belt"), P("b", "belt"))

    def test_unknown_type_has_no_edges(self):
        assert compute_edge(P("a", "culottes"), P("b", "shirt")) is None


class TestComputeEdge:
    def test_edge_is_symmetric_and_ordered_by_id(self):
        a, b = P("zz", "shirt", ["navy"]), P("aa", "jeans", ["white"])
        assert compute_edge(a, b) == compute_edge(b, a)
        assert (compute_edge(a, b).a_id, compute_edge(a, b).b_id) == ("aa", "zz")

    def test_neutral_pair_has_a_high_weight_and_explicit_reasons(self):
        edge = compute_edge(P("a", "shirt", ["white"]), P("b", "jeans", ["navy"]))
        assert edge.weight > 0.9
        assert {"COLOR_NEUTRAL", "FORMALITY_MATCH", "SEASON_MATCH"} <= codes(edge)

    def test_formality_conflict_removes_the_edge(self):
        gym = P("a", "t-shirt", formality="very-casual")
        gala = P("b", "pants", formality="very-formal")
        assert compute_edge(gym, gala) is None

    def test_formality_one_step_apart_is_penalised_but_kept(self):
        same = compute_edge(
            P("a", "shirt", formality="casual"), P("b", "jeans", formality="casual")
        )
        close = compute_edge(
            P("a", "shirt", formality="casual"), P("b", "jeans", formality="smart-casual")
        )
        assert close is not None and close.weight < same.weight
        assert "FORMALITY_CLOSE" in codes(close)

    def test_missing_formality_is_neutral_not_a_conflict(self):
        edge = compute_edge(P("a", "shirt", formality=None), P("b", "jeans", formality="formal"))
        assert edge is not None and "FORMALITY_UNKNOWN" in codes(edge)

    def test_opposite_seasons_remove_the_edge(self):
        summer = P("a", "t-shirt", seasons=("summer",))
        winter = P("b", "pants", seasons=("winter",))
        assert compute_edge(summer, winter) is None

    def test_adjacent_seasons_are_kept_with_a_lower_weight(self):
        edge = compute_edge(
            P("a", "t-shirt", seasons=("summer",)), P("b", "pants", seasons=("fall",))
        )
        assert edge is not None and "SEASON_ADJACENT" in codes(edge)

    def test_all_season_and_unknown_season_never_conflict(self):
        winter = P("a", "sweater", seasons=("winter",))
        assert compute_edge(winter, P("b", "pants", seasons=("all-season",))) is not None
        unknown = compute_edge(winter, P("c", "pants", seasons=()))
        assert unknown is not None and "SEASON_UNKNOWN" in codes(unknown)

    def test_piece_without_extracted_color_keeps_edges_with_a_neutral_score(self):
        colorless = GraphPiece("a", "shirt", "casual", ("all-season",), "solid", ())
        edge = compute_edge(colorless, P("b", "jeans", ["navy"]))
        assert edge is not None and "COLOR_UNKNOWN" in codes(edge)
        assert 0.5 < edge.weight < 1

    def test_two_patterns_clash(self):
        plain = compute_edge(P("a", "shirt"), P("b", "pants"))
        clash = compute_edge(P("a", "shirt", pattern="striped"), P("b", "pants", pattern="plaid"))
        assert "PATTERN_CLASH" in codes(clash) and clash.weight < plain.weight
        assert "PATTERN_CLASH" not in codes(
            compute_edge(P("a", "shirt", pattern="striped"), P("b", "pants"))
        )

    def test_clashing_chromatic_colors_score_below_neutral_ones(self):
        neutral = compute_edge(P("a", "shirt", ["white"]), P("b", "pants", ["navy"]))
        loud = compute_edge(P("a", "shirt", ["red"]), P("b", "pants", ["blue"]))
        assert loud.weight < neutral.weight

    def test_weights_are_within_zero_and_one(self):
        for colors in (["red"], ["navy"], ["yellow", "purple"], []):
            edge = compute_edge(P("a", "shirt", colors), P("b", "pants", ["green"]))
            assert 0 <= edge.weight <= 1


def wardrobe():
    return [
        P("t1", "t-shirt", ["white"]),
        P("t2", "shirt", ["light-blue"], "smart-casual"),
        P("t3", "t-shirt", ["black"]),
        P("b1", "jeans", ["navy"]),
        P("b2", "pants", ["beige"], "smart-casual"),
        P("f1", "sneakers", ["white"]),
        P("f2", "shoes", ["brown"], "smart-casual"),
        P("o1", "jacket", ["olive"]),
        P("d1", "dress", ["red"], "smart-casual", ("spring", "summer")),
    ]


class TestGraph:
    def test_edges_only_between_compatible_pieces(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        assert graph.edge("t1", "t2") is None
        assert graph.edge("t1", "b1") is not None
        assert graph.edge("d1", "b1") is None
        assert graph.neighbors("f1") == sorted(graph.neighbors("f1"))

    def test_incremental_upsert_equals_a_rebuild_from_scratch(self):
        incremental = WardrobeGraph()
        for piece in wardrobe():
            incremental.upsert(piece)
        incremental.upsert(P("b1", "jeans", ["black"]))  # a peça muda de cor
        changed = [P("b1", "jeans", ["black"]) if p.id == "b1" else p for p in wardrobe()]
        assert incremental.edges == WardrobeGraph.from_pieces(changed).edges

    def test_upsert_replaces_stale_edges(self):
        graph = WardrobeGraph.from_pieces(
            [P("a", "shirt", seasons=("summer",)), P("b", "pants", seasons=("summer",))]
        )
        assert graph.edge("a", "b") is not None
        graph.upsert(P("b", "pants", seasons=("winter",)))
        assert graph.edge("a", "b") is None and graph.neighbors("a") == []

    def test_remove_drops_the_piece_and_its_edges(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        assert graph.remove("b1") and "b1" not in graph
        assert all("b1" not in (e.a_id, e.b_id) for e in graph.edges)
        assert all("b1" not in graph.neighbors(p.id) for p in graph.pieces)
        assert not graph.remove("b1")

    def test_insertion_order_does_not_change_the_graph(self):
        forward = WardrobeGraph.from_pieces(wardrobe())
        backward = WardrobeGraph.from_pieces(list(reversed(wardrobe())))
        assert forward.edges == backward.edges

    def test_centrality_is_normalised(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        values = degree_centrality(graph)
        assert set(values) == {p.id for p in wardrobe()}
        assert all(0 <= v <= 1 for v in values.values())
        assert degree_centrality(WardrobeGraph()) == {}
        assert degree_centrality(WardrobeGraph.from_pieces([P("a", "shirt")])) == {"a": 0.0}


class TestOutfits:
    def test_outfits_are_complete_and_ordered_head_to_toe(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        outfits = generate_outfits(graph, top_n=50)
        assert outfits
        for outfit in outfits:
            roles = [graph.piece(i).role for i in outfit.item_ids]
            assert "footwear" in roles and roles[-1] == "footwear"
            assert (("base_top" in roles) and ("bottom" in roles)) or "full_body" in roles
            assert not ("full_body" in roles and "bottom" in roles)

    def test_one_piece_and_separates_both_appear(self):
        outfits = generate_outfits(WardrobeGraph.from_pieces(wardrobe()), top_n=100)
        assert {o.silhouette for o in outfits} == {"separates", "one_piece"}

    def test_results_are_sorted_and_explained(self):
        outfits = generate_outfits(WardrobeGraph.from_pieces(wardrobe()), top_n=10)
        scores = [o.score for o in outfits]
        assert scores == sorted(scores, reverse=True)
        top = outfits[0]
        assert top.reasons and all(0 <= r.score <= 1 for r in top.reasons)
        assert top.weakest[2] >= min(
            WardrobeGraph.from_pieces(wardrobe()).edge(top.weakest[0], top.weakest[1]).weight, 1
        )

    def test_same_input_gives_the_same_top_n_and_scores(self):
        first = generate_outfits(WardrobeGraph.from_pieces(wardrobe()), top_n=8)
        second = generate_outfits(WardrobeGraph.from_pieces(list(reversed(wardrobe()))), top_n=8)
        assert first == second

    def test_anchor_pieces_are_mandatory(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        outfits = generate_outfits(graph, top_n=20, anchor_ids=["b2"])
        assert outfits and all("b2" in o.item_ids for o in outfits)

    def test_anchor_outside_the_core_roles_is_added_to_every_look(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        outfits = generate_outfits(graph, top_n=20, anchor_ids=["o1"])
        assert outfits and all("o1" in o.item_ids for o in outfits)

    def test_incompatible_anchors_yield_nothing(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        assert generate_outfits(graph, anchor_ids=["b1", "b2"]) == []
        assert generate_outfits(graph, anchor_ids=["inexistente"]) == []

    def test_min_score_filters_weak_looks(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        assert generate_outfits(graph, top_n=100, min_score=1.01) == []

    def test_wardrobe_without_footwear_has_no_outfits(self):
        graph = WardrobeGraph.from_pieces([p for p in wardrobe() if p.role != "footwear"])
        assert generate_outfits(graph) == [] and count_outfits(graph) == 0

    def test_empty_graph(self):
        assert generate_outfits(WardrobeGraph()) == []

    def test_candidates_per_slot_bounds_the_search(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        limited = count_outfits(graph, min_score=0, candidates_per_slot=1)
        full = count_outfits(graph, min_score=0)
        assert 0 < limited < full


class TestGapAnalyzer:
    def test_missing_footwear_makes_shoes_the_top_suggestion(self):
        pieces = [p for p in wardrobe() if p.role in {"base_top", "bottom"}]
        report = analyze_gaps(WardrobeGraph.from_pieces(pieces))
        assert report.total_outfits == 0
        assert report.suggestions
        assert {s.piece.role for s in report.suggestions} == {"footwear"}
        assert report.suggestions[0].new_outfits > 0

    def test_suggestions_are_ranked_by_unlocked_outfits(self):
        report = analyze_gaps(WardrobeGraph.from_pieces(wardrobe()), top_n=10)
        gains = [s.new_outfits for s in report.suggestions]
        assert gains == sorted(gains, reverse=True)

    def test_analysis_leaves_the_graph_unchanged(self):
        graph = WardrobeGraph.from_pieces(wardrobe())
        before = (graph.edges, [p.id for p in graph.pieces])
        analyze_gaps(graph)
        assert (graph.edges, [p.id for p in graph.pieces]) == before

    def test_a_piece_that_duplicates_an_existing_one_is_not_suggested(self):
        pieces = wardrobe() + [P("w", "sneakers", ["white"])]
        names = {
            s.name for s in analyze_gaps(WardrobeGraph.from_pieces(pieces), top_n=20).suggestions
        }
        assert "white-sneakers" not in names

    def test_orphan_piece_is_reported(self):
        # Uma peça de inverno num acervo de verão só combina com quase nada.
        pieces = [
            P("t1", "t-shirt", seasons=("summer",)),
            P("b1", "shorts", seasons=("summer",)),
            P("f1", "sandals", seasons=("summer",)),
            P("w1", "pants", ["burgundy"], "very-formal", ("winter",)),
        ]
        report = analyze_gaps(WardrobeGraph.from_pieces(pieces))
        orphan = {o.item_id: o for o in report.orphans}["w1"]
        assert orphan.outfits == 0

    def test_accessories_are_never_orphans(self):
        pieces = wardrobe() + [P("belt", "belt", ["black"])]
        assert "belt" not in {
            o.item_id for o in analyze_gaps(WardrobeGraph.from_pieces(pieces)).orphans
        }

    def test_empty_wardrobe_still_suggests_a_starter_set_without_crashing(self):
        report = analyze_gaps(WardrobeGraph())
        assert report.total_outfits == 0 and report.orphans == ()

    def test_report_is_reproducible(self):
        a = analyze_gaps(WardrobeGraph.from_pieces(wardrobe()), top_n=10)
        b = analyze_gaps(WardrobeGraph.from_pieces(list(reversed(wardrobe()))), top_n=10)
        assert a == b

    def test_default_archetypes_use_only_known_types_and_colors(self):
        for name, piece in DEFAULT_ARCHETYPES:
            assert piece.role is not None, name
            assert piece.colors, name


def test_count_outfits_limit_stops_early_and_cache_follows_changes():
    pieces = [
        piece_from_names(f"top{i}", "t-shirt", ["white"], formality="casual") for i in range(3)
    ] + [
        piece_from_names("calca", "jeans", ["navy"], formality="casual"),
        piece_from_names("tenis", "sneakers", ["white"], formality="casual"),
    ]
    graph = WardrobeGraph.from_pieces(pieces)
    assert count_outfits(graph) == 3
    assert count_outfits(graph, limit=2) == 2
    before = graph.degree("calca")
    graph.remove("top0")
    assert graph.degree("calca") < before
