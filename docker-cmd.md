docker run -it --rm `
  -p 7474:7474 -p 7687:7687 `
  -e NEO4J_AUTH=none `
  -v "${HOME}\neo4j\data:/data" `
  -v "${HOME}\neo4j\epds_by_gwp:/import" `
  -e 'NEO4J_PLUGINS=[\"apoc-extended\", \"graph-data-science\", \"genai\"]' `
  neo4j:2026.02.2