# Graph Report - fgm-report  (2026-12-05)

## Corpus Check
- Corpus is ~6,700 words - fits in a single context window. You may not need a graph.

## Summary
- 102 nodes · 216 edges · 10 communities (9 shown, 1 thin omitted)
- Extraction: 100% EXTRACTED · 0% INFERRED · 0% AMBIGUOUS · INFERRED: 1 edges (avg confidence: 0.85)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- FGM Report (daily ma / Deal selection logic / app_streamlit.py (ma
- report_site.py / build_report_site() / b24_get()
- app_streamlit.py / instagram_term_segme / level_from_stage()
- date / max_levels_before_an / parse_dt()
- date / to_local_date() / max_levels_before_an
- b24_get() / fetch_deal_ids_with_ / fetch_contacts_phone
- build_report() / born_in_category() / add_booking()
- bucket_from_source_s / deal_bucket() / source_name_from_id(
- empty_counts() / grouped_region_table / render_grouped_regio
- canonical_streamlit_ / Streamlit migrated h

## God Nodes (most connected - your core abstractions)
1. `build_report()` - 23 edges
2. `build_report_site()` - 17 edges
3. `parse_dt()` - 8 edges
4. `to_local_date()` - 8 edges
5. `max_levels_before_and_on_day()` - 8 edges
6. `to_local_date()` - 8 edges
7. `b24_get()` - 7 edges
8. `max_levels_before_and_on_day()` - 7 edges
9. `FGM Report (daily manager report app)` - 7 edges
10. `last_stage_key_before_day()` - 6 edges

## Surprising Connections (you probably didn't know these)
- `requests==2.32.3` --conceptually_related_to--> `Bitrix24 REST API`  [INFERRED]
  requirements.txt → README.md
- `streamlit==1.37.0` --references--> `Streamlit`  [EXTRACTED]
  requirements.txt → README.md

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Report counting pipeline** — readme_deal_selection, readme_crm_stagehistory_list, readme_funnel_levels, readme_base_reactivation, readme_region_booking_method [EXTRACTED 1.00]
- **Runtime dependencies** — requirements_streamlit_pin, requirements_requests_pin, readme_streamlit [INFERRED 0.85]

## Communities (10 total, 1 thin omitted)

### Community 0 - "FGM Report (daily ma / Deal selection logic / app_streamlit.py (ma"
Cohesion: 0.12
Nodes (18): app_streamlit.py (main app), База (reactivation) logic, Bitrix24 REST API, crm.stagehistory.list, CSV export, Deal selection logic, Direction: Інстаграм (CRM FGM), Direction: Сайт (воронка 47) (+10 more)

### Community 1 - "report_site.py / build_report_site() / b24_get()"
Cohesion: 0.24
Nodes (14): add_booking(), add_levels(), b24_get(), booking_method_from_raw(), bucket_from_source_site(), build_report_site(), empty_counts(), fetch_all_deals_site() (+6 more)

### Community 2 - "app_streamlit.py / instagram_term_segme / level_from_stage()"
Cohesion: 0.16
Nodes (5): auth_block(), instagram_term_segment(), level_from_stage(), _norm(), site_level_from_stage()

### Community 3 - "date / max_levels_before_an / parse_dt()"
Cohesion: 0.33
Nodes (11): deal_direction(), has_real_stage_change_on_day(), last_stage_change_before_day(), last_stage_key_before_day(), levels_gained_on_day(), max_levels_before_and_on_day(), moved_to_category_on_day(), parse_dt() (+3 more)

### Community 4 - "date / to_local_date() / max_levels_before_an"
Cohesion: 0.36
Nodes (10): has_real_stage_change_on_day(), is_modified_on(), last_stage_change_before_day(), last_stage_key_before_day(), level_from_stage_site(), levels_for_base_report(), levels_gained_on_day(), max_levels_before_and_on_day() (+2 more)

### Community 5 - "b24_get() / fetch_deal_ids_with_ / fetch_contacts_phone"
Cohesion: 0.22
Nodes (8): b24_get(), fetch_contacts_phones(), fetch_deal_ids_with_stage_change_on_day(), fetch_deal_userfield_enum_map(), fetch_deals_by_ids(), fetch_stagehistory(), local_day_bounds(), normalize_phone()

### Community 6 - "build_report() / born_in_category() / add_booking()"
Cohesion: 0.25
Nodes (8): add_booking(), add_levels(), booking_method_from_raw(), born_in_category(), build_report(), phone_region_group_from_raw(), phone_region_label_from_raw(), term_text_from_raw()

### Community 7 - "bucket_from_source_s / deal_bucket() / source_name_from_id("
Cohesion: 0.67
Nodes (4): bucket_from_source_instagram(), bucket_from_source_site(), deal_bucket(), source_name_from_id()

### Community 8 - "empty_counts() / grouped_region_table / render_grouped_regio"
Cohesion: 0.50
Nodes (3): empty_counts(), grouped_region_table(), render_grouped_region_table()

## Knowledge Gaps
- **10 isolated node(s):** `Funnel levels (Взято, Дозвон, ЦА, Зацікавлені, Запис)`, `База (reactivation) logic`, `Region (Україна/Закордон) and booking method`, `Direction: Інстаграм (CRM FGM)`, `CSV export` (+5 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 20 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **1 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `build_report()` connect `build_report() / born_in_category() / add_booking()` to `app_streamlit.py / instagram_term_segme / level_from_stage()`, `date / max_levels_before_an / parse_dt()`, `b24_get() / fetch_deal_ids_with_ / fetch_contacts_phone`, `bucket_from_source_s / deal_bucket() / source_name_from_id(`, `empty_counts() / grouped_region_table / render_grouped_regio`?**
  _High betweenness centrality (0.026) - this node is a cross-community bridge._
- **What connects `Funnel levels (Взято, Дозвон, ЦА, Зацікавлені, Запис)`, `База (reactivation) logic`, `Region (Україна/Закордон) and booking method` to the rest of the system?**
  _10 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `FGM Report (daily ma / Deal selection logic / app_streamlit.py (ma` be split into smaller, more focused modules?**
  _Cohesion score 0.11764705882352941 - nodes in this community are weakly interconnected._
- **Why does `fetch_deal_userfield_enum_map()` connect `b24_get() / fetch_deal_ids_with_ / fetch_contacts_phone` to `app_streamlit.py / instagram_term_segme / level_from_stage()`, `build_report() / born_in_category() / add_booking()`?**
  _High betweenness centrality (0.016) - this node is a cross-community bridge._