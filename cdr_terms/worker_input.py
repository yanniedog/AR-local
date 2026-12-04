"""Bound the transport using the same encoded payload at admission and dispatch."""
from .identity import canonical_json

MAX_INPUT_BYTES = 600_000


def worker_input(extraction_id, context_sha, context, source_text, structure):
    payload = {'extraction_id': extraction_id, 'context_sha256': context_sha,
               'context': context, 'source_text': source_text}
    if structure is not None:
        # Locators point into source_text. The retained association keeps the
        # full clause text and identities for independent verification.
        payload['reviewed_structure'] = {
            **structure, 'clauses': {key: {'locator': clause['locator']}
                                    for key, clause in structure['clauses'].items()}}
    if 'historical_target' in context:
        from .historical import historical_scope
        payload['expected_historical_scope'] = historical_scope(context['historical_target'])
    if 'incorporated_target' in context:
        from .incorporated import output_scope
        payload['expected_incorporated_scope'] = output_scope(context['incorporated_target'])
    if len(canonical_json(payload).encode('utf-8')) > MAX_INPUT_BYTES:
        raise ValueError('complete_document_chunking_required')
    return payload
