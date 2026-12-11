"""Collectors. Each one writes normalised "documents" to data/raw/<source>.json.

Document schema (one dict per post / comment / caption):
    doc_id       globally unique, e.g. "reddit:t1_abc123"
    source       "reddit" | "instagram"
    kind         "post" | "comment" | "caption"
    author       username (used for per-author capping, never shown in scores)
    text         the text to analyse
    context      parent post title / caption, helps the LLM read sarcasm and replies
    url          link back to the original, shown in the UI as evidence
    created_at   ISO-8601 UTC
    score        upvotes or likes (engagement signal)
    owner_restaurant_id  set when the restaurant itself wrote it (always promotional)
"""
