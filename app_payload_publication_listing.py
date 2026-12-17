"""Release capacity checks and authenticated pagination for publication assets.

No deletions. A failed/ambiguous enumeration is never treated as an empty set.
"""
import json
import re

from app_payload_revisions_state import RevisionError

RELEASE_ASSET_LIMIT = 1000


def github_pages(output):
    """Decode the JSON array per page emitted by gh api --paginate --jq.

    The installed Pi CLI predates --slurp. Accept whitespace between complete
    documents, but never ignore a partial final document or an empty response.
    """
    decoder = json.JSONDecoder()
    pages = []
    cursor = 0
    while cursor < len(output):
        if output[cursor] in " \t\r\n":
            cursor += 1
            continue
        page, cursor = decoder.raw_decode(output, cursor)
        if not isinstance(page, list):
            raise ValueError("expected a GitHub array page")
        pages.append(page)
    if not pages:
        raise ValueError("missing GitHub array page")
    return pages


def check_release_capacity(tag, existing, required):
    """Count replacements once and reserve space for the final controls."""
    additions = set(required) - existing
    remaining = RELEASE_ASSET_LIMIT - len(existing) - len(additions)
    print(f"[app_payload] tag={tag} existing_assets={len(existing)} "
          f"new_assets={len(additions)} remaining_slots={remaining}", flush=True)
    if remaining < 0:
        raise RevisionError("release asset capacity exceeded before upload; preserve existing assets")


def list_asset_names(gh, repo, tag, *, runner):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or not re.fullmatch(r'[A-Za-z0-9_.-]+', tag):
        raise RevisionError('invalid release listing target')
    def request(arguments):
        result = runner([gh, 'api', *arguments], capture_output=True, text=True, timeout=300)
        if result.returncode or len(result.stdout) > 8 * 1024 * 1024:
            raise RevisionError('complete authenticated asset listing failed')
        try: return github_pages(result.stdout) if '--paginate' in arguments else json.loads(result.stdout)
        except (ValueError, RecursionError): raise RevisionError('invalid complete asset listing') from None
    release = request(['--jq', '{id,tag_name,assets:(.assets|map({id,name}))}',
                       f'repos/{repo}/releases/tags/{tag}'])
    if (not isinstance(release, dict) or release.get('tag_name') != tag
            or not isinstance(release.get('assets'), list)
            or type(release.get('id')) is not int or release['id'] <= 0):
        raise RevisionError('release listing identity differs')
    pages = request(['--paginate', '--jq', 'map({id,name})',
                     f"repos/{repo}/releases/{release['id']}/assets?per_page=100"])
    if not isinstance(pages, list) or not 1 <= len(pages) <= 100:
        raise RevisionError('invalid asset pagination')
    names = set(); identities = {}
    for page in pages:
        if not isinstance(page, list) or len(page) > 100:
            raise RevisionError('invalid asset page')
        for asset in page:
            if (not isinstance(asset, dict) or type(asset.get('id')) is not int or asset['id'] <= 0
                    or not isinstance(asset.get('name'), str) or not asset['name'] or len(asset['name']) > 255
                    or asset['name'] in names or asset['id'] in identities):
                raise RevisionError('ambiguous release asset listing')
            names.add(asset['name']); identities[asset['id']] = asset['name']
    # The independent tag response catches short listings and concurrent
    # replacement, including a delete/re-upload under the original name.
    if (len(release['assets']) != len(names)
            or any(not isinstance(item, dict) or type(item.get('id')) is not int
                   or identities.get(item['id']) != item.get('name') or not item.get('name')
                   for item in release['assets'])
            or len({item['id'] for item in release['assets']}) != len(names)):
        raise RevisionError('release inventory changed or pagination incomplete')
    return names
