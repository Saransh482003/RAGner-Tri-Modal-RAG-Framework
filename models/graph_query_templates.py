"""
Cypher templates for the Knowledge-Graph pipeline.

Graph model (v2, backward compatible with the original Entity/CONNECTED_TO graph):
  (:Entity {id, project, aliases, alias_text, entity_type, description, degree})
  (:Entity)-[:CONNECTED_TO {type, project, source_doc, source_docs, evidence, source_text, chunk_ids, weight, inferred}]->(:Entity)
  (:Entity)-[:MENTIONED_IN {count}]->(:Chunk {id, project, text, source, page_number, chunk_index, chunk_type})
  (:Chunk)-[:PART_OF]->(:Document {id, project, summary})     (:Chunk)-[:NEXT_CHUNK]->(:Chunk)
  (:Entity)-[:IN_COMMUNITY]->(:Community {id, project, title, summary, size, rank})
  (:Ontology {project, relations})

All templates are parameterised; `$project = null` means "all projects" (global corpus search).
No APOC / GDS procedures are required.
"""

GRAPH_TEMPLATES = {
    "direct_connections": {
        "description": "Finds everything directly connected to a single entity (1-hop). Use for facts, attributes, and immediate relationships. (e.g., 'What did X do?', 'Who is X?', 'What does X own?')",
        "cypher": """
            MATCH (n:Entity)-[r:CONNECTED_TO]-(m:Entity)
            WHERE ($project IS NULL OR (n.project = $project AND r.project = $project))
              AND toLower(n.id) CONTAINS toLower($entity)
            WITH n, r, m, CASE WHEN toLower(n.id) = toLower($entity) THEN 0 ELSE 1 END AS exactness
            RETURN DISTINCT startNode(r).id AS source, r.type AS relation, endNode(r).id AS target,
                   coalesce(r.evidence, r.source_text) AS narrative, r.source_doc AS source_doc, r.project AS source_company,
                   exactness, size(n.id) AS name_length, coalesce(r.weight, 1.0) AS weight
            ORDER BY exactness, name_length, weight DESC
            LIMIT 25
        """,
        "required_params": ["entity"]
    },
    "deep_context": {
        "description": "Finds the extended network around an entity (2-hops). Use when the user asks for broad context, a deep dive, or 'Tell me everything about X's ecosystem'.",
        "cypher": """
            MATCH (n:Entity)-[r1:CONNECTED_TO]-(m:Entity)-[r2:CONNECTED_TO]-(o:Entity)
            WHERE ($project IS NULL OR (n.project = $project AND r1.project = $project AND r2.project = $project))
              AND toLower(n.id) CONTAINS toLower($entity)
              AND o <> n
            WITH n, r1, m, r2, o, CASE WHEN toLower(n.id) = toLower($entity) THEN 0 ELSE 1 END AS exactness
            RETURN DISTINCT n.id AS source, r1.type AS relation1, m.id AS intermediate, r2.type AS relation2, o.id AS target,
                   coalesce(r1.evidence, r1.source_text) AS narrative1, coalesce(r2.evidence, r2.source_text) AS narrative2,
                   exactness, size(n.id) AS name_length
            ORDER BY exactness, name_length
            LIMIT 25
        """,
        "required_params": ["entity"]
    },
    "shortest_path": {
        "description": "Finds how two different entities are connected to each other. Use when the user asks 'How is X related to Y?', 'What is the connection between X and Y?', or 'Link X to Y'.",
        "cypher": """
            MATCH (n:Entity)
            WHERE ($project IS NULL OR n.project = $project) AND toLower(n.id) CONTAINS toLower($entity1)
            WITH n ORDER BY size(n.id) LIMIT 3
            MATCH (m:Entity)
            WHERE ($project IS NULL OR m.project = $project) AND toLower(m.id) CONTAINS toLower($entity2) AND m <> n
            WITH n, m ORDER BY size(m.id) LIMIT 9
            MATCH p = shortestPath((n)-[:CONNECTED_TO*1..4]-(m))
            WHERE all(r IN relationships(p) WHERE $project IS NULL OR r.project = $project)
            RETURN [x IN nodes(p) | x.id] AS path_nodes, [r IN relationships(p) | r.type] AS path_relations,
                   [r IN relationships(p) | coalesce(r.evidence, r.source_text)] AS path_narratives
            ORDER BY length(p)
            LIMIT 5
        """,
        "required_params": ["entity1", "entity2"]
    },
    "shared_connections": {
        "description": "Finds entities that are mutually connected to two target entities. Use when the user asks 'What do X and Y have in common?' or 'What connects X and Y?'.",
        "cypher": """
            MATCH (n:Entity)-[r1:CONNECTED_TO]-(common:Entity)-[r2:CONNECTED_TO]-(m:Entity)
            WHERE ($project IS NULL OR (r1.project = $project AND r2.project = $project))
              AND toLower(n.id) CONTAINS toLower($entity1) AND toLower(m.id) CONTAINS toLower($entity2)
              AND n <> m AND common <> n AND common <> m
            RETURN DISTINCT n.id AS entity1, r1.type AS relation1, common.id AS shared_entity, r2.type AS relation2, m.id AS entity2,
                   coalesce(r1.evidence, r1.source_text) AS narrative1, coalesce(r2.evidence, r2.source_text) AS narrative2
            LIMIT 15
        """,
        "required_params": ["entity1", "entity2"]
    },
    "relationship_search": {
        "description": "Finds entities connected by a specific verb/action. Use when the user asks 'Who [action] X?' (e.g., 'Who acquired X?', 'What did X invest in?').",
        "cypher": """
            MATCH (n:Entity)-[r:CONNECTED_TO]-(m:Entity)
            WHERE ($project IS NULL OR (n.project = $project AND r.project = $project))
              AND toLower(r.type) CONTAINS toLower($action_verb) AND toLower(n.id) CONTAINS toLower($entity)
            RETURN DISTINCT startNode(r).id AS source, r.type AS relation, endNode(r).id AS target,
                   coalesce(r.evidence, r.source_text) AS narrative, size(n.id) AS name_length
            ORDER BY name_length
            LIMIT 20
        """,
        "required_params": ["entity", "action_verb"]
    },
    "top_hubs": {
        "description": "Finds the most connected, important, or central entities in the graph. Use when the user asks 'Who are the key players?', 'What are the main concepts?', or 'Who is the most important?'.",
        "cypher": """
            MATCH (n:Entity)-[r:CONNECTED_TO]-()
            WHERE ($project IS NULL OR (n.project = $project AND r.project = $project))
            RETURN n.id AS important_entity, count(r) AS degree_of_connection
            ORDER BY degree_of_connection DESC, important_entity
            LIMIT 15
        """,
        "required_params": []
    }
}


SCHEMA_STATEMENTS = [
    "CREATE CONSTRAINT IF NOT EXISTS FOR (e:Entity) REQUIRE (e.id, e.project) IS UNIQUE",
    "CREATE CONSTRAINT chunk_id_unique IF NOT EXISTS FOR (c:Chunk) REQUIRE c.id IS UNIQUE",
    "CREATE CONSTRAINT document_key_unique IF NOT EXISTS FOR (d:Document) REQUIRE (d.id, d.project) IS UNIQUE",
    "CREATE CONSTRAINT community_id_unique IF NOT EXISTS FOR (c:Community) REQUIRE c.id IS UNIQUE",
    "CREATE CONSTRAINT ontology_project_unique IF NOT EXISTS FOR (o:Ontology) REQUIRE o.project IS UNIQUE",
    "CREATE INDEX entity_id_idx IF NOT EXISTS FOR (e:Entity) ON (e.id)",
    "CREATE INDEX entity_project_idx IF NOT EXISTS FOR (e:Entity) ON (e.project)",
    "CREATE INDEX chunk_project_idx IF NOT EXISTS FOR (c:Chunk) ON (c.project)",
    "CREATE INDEX community_project_idx IF NOT EXISTS FOR (c:Community) ON (c.project)",
    "CREATE INDEX connected_to_project_idx IF NOT EXISTS FOR ()-[r:CONNECTED_TO]-() ON (r.project)",
    "CREATE FULLTEXT INDEX entity_search IF NOT EXISTS FOR (e:Entity) ON EACH [e.id, e.alias_text]",
    "CREATE FULLTEXT INDEX chunk_search IF NOT EXISTS FOR (c:Chunk) ON EACH [c.text]",
]


GRAPH_QUERIES = {
    "list_indexes": "SHOW INDEXES YIELD name, state RETURN name, state",

    "project_lexicon": """
        MATCH (e:Entity)
        WHERE $project IS NULL OR e.project = $project
        RETURN e.id AS id, e.project AS project, coalesce(e.aliases, []) AS aliases,
               size([(e)-[:CONNECTED_TO]-() | 1]) AS degree,
               size([(e)-[:MENTIONED_IN]->() | 1]) AS mentions
    """,

    "neighbors": """
        MATCH (e:Entity)-[r:CONNECTED_TO]-(m:Entity)
        WHERE e.id IN $ids AND ($project IS NULL OR (e.project = $project AND r.project = $project))
        RETURN elementId(r) AS rid, e.id AS from_id, m.id AS to_id,
               startNode(r).id AS source, endNode(r).id AS target, r.type AS relation, r.project AS project,
               r.source_doc AS source_doc, coalesce(r.evidence, '') AS evidence, coalesce(r.chunk_ids, []) AS chunk_ids,
               coalesce(r.weight, 1.0) AS weight, coalesce(r.inferred, false) AS inferred,
               r.source_text IS NOT NULL AS has_text
    """,

    "edge_texts": """
        MATCH ()-[r:CONNECTED_TO]->()
        WHERE elementId(r) IN $rids
        RETURN elementId(r) AS rid, r.source_text AS text, r.source_doc AS source_doc
    """,

    "chunks_for_entities": """
        MATCH (e:Entity)-[m:MENTIONED_IN]->(c:Chunk)
        WHERE e.id IN $ids AND ($project IS NULL OR (e.project = $project AND c.project = $project))
        RETURN c.id AS chunk_id, collect(DISTINCT e.id) AS entities, sum(coalesce(m.count, 1)) AS mentions
    """,

    "chunk_texts": """
        MATCH (c:Chunk)
        WHERE c.id IN $ids
        RETURN c.id AS chunk_id, c.text AS text, c.source AS source, c.page_number AS page_number,
               c.chunk_index AS chunk_index, c.chunk_type AS chunk_type, c.project AS project
    """,

    "next_chunks": """
        MATCH (c:Chunk)-[:NEXT_CHUNK]->(n:Chunk)
        WHERE c.id IN $ids
        RETURN c.id AS chunk_id, n.id AS next_id, n.text AS text, n.source AS source
    """,

    "chunk_entities": """
        MATCH (e:Entity)-[:MENTIONED_IN]->(c:Chunk)
        WHERE c.id IN $ids
        RETURN c.id AS chunk_id, collect(DISTINCT e.id) AS entities
    """,

    "chunk_fulltext": """
        CALL db.index.fulltext.queryNodes('chunk_search', $query) YIELD node, score
        WHERE $project IS NULL OR node.project = $project
        RETURN node.id AS chunk_id, score
        ORDER BY score DESC
        LIMIT $limit
    """,

    "project_chunks": """
        MATCH (c:Chunk)
        WHERE $project IS NULL OR c.project = $project
        RETURN c.id AS chunk_id, c.text AS text, c.source AS source, c.page_number AS page_number
    """,

    "shortest_paths": """
        MATCH (a:Entity), (b:Entity)
        WHERE a.id IN $source_ids AND b.id IN $target_ids AND a <> b
          AND ($project IS NULL OR (a.project = $project AND b.project = $project))
        MATCH p = shortestPath((a)-[:CONNECTED_TO*1..{max_hops}]-(b))
        WHERE all(r IN relationships(p) WHERE $project IS NULL OR r.project = $project)
        RETURN [n IN nodes(p) | n.id] AS nodes,
               [r IN relationships(p) | {{rid: elementId(r), source: startNode(r).id, target: endNode(r).id,
                    relation: r.type, source_doc: r.source_doc, evidence: coalesce(r.evidence, ''),
                    chunk_ids: coalesce(r.chunk_ids, []), weight: coalesce(r.weight, 1.0), inferred: coalesce(r.inferred, false),
                    has_text: r.source_text IS NOT NULL}}] AS rels
        ORDER BY length(p)
        LIMIT $limit
    """,

    "summaries": """
        MATCH (n)
        WHERE (n:Community OR n:Document) AND n.summary IS NOT NULL AND n.summary <> ''
          AND ($project IS NULL OR n.project = $project)
        RETURN n.id AS id, CASE WHEN n:Community THEN 'community' ELSE 'document' END AS kind,
               coalesce(n.title, n.id) AS title, n.summary AS summary, coalesce(n.rank, 0) AS rank, n.project AS project
    """,

    "community_members": """
        MATCH (e:Entity)-[:IN_COMMUNITY]->(c:Community)
        WHERE c.id IN $ids
        RETURN c.id AS community_id, collect(e.id) AS members
    """,

    "legacy_texts": """
        MATCH ()-[r:CONNECTED_TO]->()
        WHERE ($project IS NULL OR r.project = $project) AND r.source_text IS NOT NULL
        RETURN DISTINCT r.source_text AS text, r.source_doc AS source_doc
        LIMIT $limit
    """,

    "relation_types": """
        MATCH ()-[r:CONNECTED_TO]->()
        WHERE $project IS NULL OR r.project = $project
        RETURN r.type AS relation, count(*) AS uses
        ORDER BY uses DESC
        LIMIT $limit
    """,

    "project_stats": """
        OPTIONAL MATCH (e:Entity) WHERE $project IS NULL OR e.project = $project
        WITH count(e) AS entities
        OPTIONAL MATCH (c:Chunk) WHERE $project IS NULL OR c.project = $project
        WITH entities, count(c) AS chunks
        OPTIONAL MATCH (k:Community) WHERE $project IS NULL OR k.project = $project
        RETURN entities, chunks, count(k) AS communities
    """,

    "project_edges": """
        MATCH (s:Entity)-[r:CONNECTED_TO]->(t:Entity)
        WHERE r.project = $project
        RETURN elementId(r) AS rid, s.id AS source, t.id AS target, r.type AS relation, r.source_doc AS source_doc,
               coalesce(r.evidence, '') AS evidence, r.source_text AS source_text, r.chunk_ids AS chunk_ids,
               coalesce(r.weight, 1.0) AS weight, coalesce(r.inferred, false) AS inferred
    """,

    "get_ontology": "MATCH (o:Ontology {project: $project}) RETURN o.relations AS relations",
    "set_ontology": "MERGE (o:Ontology {project: $project}) SET o.relations = $relations, o.updated_at = timestamp()",

    "upsert_documents": """
        UNWIND $rows AS row
        MERGE (d:Document {id: row.id, project: row.project})
        SET d.summary = coalesce(row.summary, d.summary), d.updated_at = timestamp()
    """,

    "upsert_chunks": """
        UNWIND $rows AS row
        MERGE (c:Chunk {id: row.id})
        SET c.text = row.text, c.project = row.project, c.source = row.source, c.page_number = row.page_number,
            c.chunk_index = row.chunk_index, c.chunk_type = row.chunk_type
        MERGE (d:Document {id: row.source, project: row.project})
        MERGE (c)-[:PART_OF]->(d)
    """,

    "link_next_chunks": """
        UNWIND $rows AS row
        MATCH (a:Chunk {id: row.a}), (b:Chunk {id: row.b})
        MERGE (a)-[:NEXT_CHUNK]->(b)
    """,

    "upsert_entities": """
        UNWIND $rows AS row
        MERGE (e:Entity {id: row.id, project: row.project})
        SET e.aliases = [x IN coalesce(e.aliases, []) WHERE NOT x IN row.aliases] + row.aliases,
            e.entity_type = coalesce(row.entity_type, e.entity_type),
            e.description = CASE WHEN row.description IS NOT NULL AND size(row.description) > size(coalesce(e.description, ''))
                                 THEN row.description ELSE e.description END
        SET e.alias_text = reduce(acc = '', a IN e.aliases | acc + ' ' + a)
    """,

    "upsert_mentions": """
        UNWIND $rows AS row
        MATCH (e:Entity {id: row.entity, project: row.project})
        MATCH (c:Chunk {id: row.chunk_id})
        MERGE (e)-[m:MENTIONED_IN]->(c)
        SET m.count = row.count
    """,

    "upsert_relations": """
        UNWIND $rows AS row
        MATCH (s:Entity {id: row.source, project: row.project})
        MATCH (t:Entity {id: row.target, project: row.project})
        MERGE (s)-[r:CONNECTED_TO {type: row.relation, project: row.project}]->(t)
        SET r.chunk_ids = CASE WHEN row.chunk_id IS NULL OR row.chunk_id IN coalesce(r.chunk_ids, []) THEN coalesce(r.chunk_ids, [])
                               ELSE coalesce(r.chunk_ids, []) + row.chunk_id END,
            r.source_docs = CASE WHEN row.source_doc IN coalesce(r.source_docs, []) THEN r.source_docs
                                 ELSE coalesce(r.source_docs, []) + row.source_doc END,
            r.source_doc = coalesce(r.source_doc, row.source_doc),
            r.evidence = CASE WHEN r.evidence IS NULL OR r.evidence = '' THEN row.evidence ELSE r.evidence END,
            r.source_text = CASE WHEN r.source_text IS NULL OR r.source_text = '' THEN row.evidence ELSE r.source_text END,
            r.inferred = coalesce(r.inferred, true) AND row.inferred
        SET r.weight = toFloat(CASE WHEN size(r.chunk_ids) = 0 THEN 1 ELSE size(r.chunk_ids) END) * CASE WHEN r.inferred THEN 0.5 ELSE 1.0 END
    """,

    "set_edge_chunks": """
        UNWIND $rows AS row
        MATCH ()-[r:CONNECTED_TO]->()
        WHERE elementId(r) = row.rid
        SET r.chunk_ids = row.chunk_ids, r.weight = coalesce(r.weight, 1.0),
            r.evidence = CASE WHEN r.evidence IS NULL OR r.evidence = '' THEN row.evidence ELSE r.evidence END
    """,

    "merge_entity_out": """
        MATCH (d:Entity {id: $dup, project: $project})-[r:CONNECTED_TO]->(t:Entity)
        MATCH (c:Entity {id: $canonical, project: $project})
        WITH c, r, t, d
        WHERE t <> c AND t <> d
        MERGE (c)-[n:CONNECTED_TO {type: r.type, project: r.project}]->(t)
        SET n.chunk_ids = coalesce(n.chunk_ids, []) + [x IN coalesce(r.chunk_ids, []) WHERE NOT x IN coalesce(n.chunk_ids, [])],
            n.source_doc = coalesce(n.source_doc, r.source_doc), n.source_text = coalesce(n.source_text, r.source_text),
            n.evidence = coalesce(n.evidence, r.evidence), n.weight = coalesce(n.weight, 0) + coalesce(r.weight, 1.0),
            n.inferred = coalesce(n.inferred, r.inferred)
        DELETE r
    """,

    "merge_entity_in": """
        MATCH (s:Entity)-[r:CONNECTED_TO]->(d:Entity {id: $dup, project: $project})
        MATCH (c:Entity {id: $canonical, project: $project})
        WITH c, r, s, d
        WHERE s <> c AND s <> d
        MERGE (s)-[n:CONNECTED_TO {type: r.type, project: r.project}]->(c)
        SET n.chunk_ids = coalesce(n.chunk_ids, []) + [x IN coalesce(r.chunk_ids, []) WHERE NOT x IN coalesce(n.chunk_ids, [])],
            n.source_doc = coalesce(n.source_doc, r.source_doc), n.source_text = coalesce(n.source_text, r.source_text),
            n.evidence = coalesce(n.evidence, r.evidence), n.weight = coalesce(n.weight, 0) + coalesce(r.weight, 1.0),
            n.inferred = coalesce(n.inferred, r.inferred)
        DELETE r
    """,

    "merge_entity_finish": """
        MATCH (d:Entity {id: $dup, project: $project}), (c:Entity {id: $canonical, project: $project})
        OPTIONAL MATCH (d)-[m:MENTIONED_IN]->(ch:Chunk)
        FOREACH (_ IN CASE WHEN ch IS NULL THEN [] ELSE [1] END | MERGE (c)-[:MENTIONED_IN]->(ch))
        WITH DISTINCT d, c
        SET c.aliases = [x IN coalesce(c.aliases, []) WHERE NOT x IN ([d.id] + coalesce(d.aliases, []))] + [d.id] + [x IN coalesce(d.aliases, []) WHERE x <> c.id]
        SET c.alias_text = reduce(acc = '', a IN c.aliases | acc + ' ' + a)
        DETACH DELETE d
    """,

    "update_entity_degree": """
        MATCH (e:Entity)
        WHERE e.project = $project
        SET e.degree = size([(e)-[:CONNECTED_TO]-() | 1])
    """,

    "delete_communities": "MATCH (c:Community {project: $project}) DETACH DELETE c",

    "create_communities": """
        UNWIND $rows AS row
        MERGE (c:Community {id: row.id})
        SET c.project = row.project, c.title = row.title, c.summary = row.summary, c.size = row.size, c.rank = row.rank
        WITH c, row
        UNWIND row.members AS member
        MATCH (e:Entity {id: member, project: row.project})
        MERGE (e)-[:IN_COMMUNITY]->(c)
    """,

    "delete_project_batch": """
        MATCH (n)
        WHERE n.project = $project OR n.project_name = $project
        WITH n LIMIT $batch
        DETACH DELETE n
        RETURN count(*) AS deleted
    """,
}
