"""Verified, immutable reuse of one complete v4 asset transaction."""
from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
import re
from urllib.parse import urlsplit

from src.asset_resolver.v4 import adapt_asset_directive_v4
from src.asset_resolver.resolver import _decode_raster, _pixel_orientation_local, _select_primary_source, _safe_component, _search_asset_leaf
from src.schemas.assets import AssetManifest, AssetResolutionResult, AssetTransactionEvidence
from src.schemas.v4.direction import AssetDirectiveV4
from src.schemas.v4.content import canonical_json_v4, canonical_sha256_v4
from src.visual_runtime.artifact_identity import (
    ArtifactBindingError, ArtifactPaths, _atomic_write_at, _lease_context,
    _open_absolute_directory, _read_file_at, read_verified_artifact_snapshot,
    revalidate_artifact_paths, fingerprint_directory_at,
)

_MARKER = '.v4-reuse.json'


def _missing(error: BaseException) -> bool:
    while error is not None:
        if isinstance(error, FileNotFoundError):
            return True
        error = error.__cause__
    return False


_DIGEST = re.compile(r'^[0-9a-f]{64}$')


def _directives(values: tuple[AssetDirectiveV4, ...]) -> tuple[AssetDirectiveV4, ...]:
    if type(values) is not tuple or any(type(v) is not AssetDirectiveV4 for v in values):
        raise ValueError('asset reuse requires exact directive tuples')
    result = tuple(AssetDirectiveV4.model_validate_json(v.model_dump_json()) for v in values)
    if len({v.directive_id for v in result}) != len(result):
        raise ValueError('asset reuse directives are duplicated')
    return result


def _validate_item(item, directive, paths):
    if (item.page_id != directive.page_id or item.run_id != paths.identity.run_id
        or item.transaction_id != paths.identity.revision_id
        or item.security_status != 'approved' or item.human_decision != 'pending'):
        raise ValueError('asset reuse item ownership or approval invalid')
    if not item.provider.strip() or not item.license.strip() or any(
        char in item.provider + item.license for char in '\x00\r\n'
    ):
        raise ValueError('asset reuse provider or license invalid')
    adapted = adapt_asset_directive_v4(directive)
    permitted_sources = {_select_primary_source(adapted), adapted.fallback_source}
    actual_source = {'generated': 'generate', 'search': 'search'}.get(item.source_kind)
    if actual_source not in permitted_sources:
        raise ValueError('asset reuse source does not match directive')
    provenance = dict(item.internal_provenance)
    if item.source_kind == 'generated':
        if (item.license != 'internal-generated' or set(provenance) != {
            'provider', 'model', 'prompt_sha256', 'response_sha256', 'generated_at'
        } or provenance['provider'] != item.provider or not provenance['model'].strip()
            or not _DIGEST.fullmatch(provenance['prompt_sha256'])
            or not _DIGEST.fullmatch(provenance['response_sha256'])):
            raise ValueError('asset reuse generated provenance invalid')
        prompt = adapted.query_or_prompt or adapted.role.replace('_', ' ')
        if provenance['prompt_sha256'] != hashlib.sha256(prompt.encode()).hexdigest():
            raise ValueError('asset reuse generated prompt binding invalid')
        try:
            timestamp = datetime.fromisoformat(provenance['generated_at'])
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('asset reuse generated timestamp invalid') from None
    elif item.source_kind == 'search':
        if set(provenance) != {'provider', 'source_url', 'author'} or provenance['provider'] != item.provider:
            raise ValueError('asset reuse search provenance invalid')
        url = urlsplit(provenance['source_url'])
        domains = {'pexels': {'pexels.com', 'www.pexels.com'},
                   'unsplash': {'unsplash.com', 'www.unsplash.com'}}
        if url.scheme != 'https' or url.hostname not in domains.get(item.provider, set()) or url.username or url.password or url.port not in (None, 443):
            raise ValueError('asset reuse search source invalid')
    else:
        raise ValueError('asset reuse unsupported source kind')
    snapshot = read_verified_artifact_snapshot(item.local_path, item.sha256, containment_root=paths.asset_root)
    _, extension, width, height = _decode_raster(snapshot.raw)
    if item.source_kind == 'generated':
        if item.asset_id != f'generated-{directive.directive_id}':
            raise ValueError('asset reuse generated asset identity invalid')
        expected_relatives = {Path('generated') / f'{_safe_component(directive.directive_id)}-{item.sha256[:16]}{extension}'}
    else:
        if not item.asset_id.startswith(item.provider + '-') or not item.asset_id[len(item.provider) + 1:]:
            raise ValueError('asset reuse search asset identity invalid')
        expected_relatives = {
            Path('search') / _search_asset_leaf(directive.directive_id, item.asset_id, item.sha256, extension),
            # Existing approved results retain their original filename.
            Path('search') / f'{_safe_component(directive.directive_id)}-{_safe_component(item.asset_id)}-{item.sha256[:16]}{extension}',
        }
    if Path(item.local_path) not in {paths.asset_root / relative for relative in expected_relatives}:
        raise ValueError('asset reuse source filename is not canonical')
    if (width, height) != (item.width, item.height) or width < directive.min_width or height < directive.min_height:
        raise ValueError('asset reuse image dimensions invalid')
    if directive.orientation != 'any' and _pixel_orientation_local(width, height) != directive.orientation:
        raise ValueError('asset reuse image orientation invalid')
    return snapshot.raw


def reuse_asset_resolution_for_revision(*, source_result: AssetResolutionResult, source_result_sha256: str,
        source_paths: ArtifactPaths, source_directives: tuple[AssetDirectiveV4, ...],
        target_paths: ArtifactPaths, target_directives: tuple[AssetDirectiveV4, ...]) -> AssetResolutionResult | None:
    """Validate an old transaction and copy identical directives into a new revision.

    The caller must pin source_result_sha256 at the original successful resolution,
    independently of the supplied source result.
    A target marker binds retries to the complete source result and directive tuple.
    Existing target files are only accepted after descriptor-safe byte verification.
    """
    try:
        source = revalidate_artifact_paths(source_paths)
        target = revalidate_artifact_paths(target_paths)
        if (source.identity.run_id != target.identity.run_id or source.identity.candidate_id != target.identity.candidate_id
            or source.identity.revision_id == target.identity.revision_id or source.base_root != target.base_root):
            raise ValueError('asset reuse identities do not form a revision pair')
        old_directives, new_directives = _directives(source_directives), _directives(target_directives)
        if type(source_result) is not AssetResolutionResult:
            raise ValueError('asset reuse requires exact source result')
        result = AssetResolutionResult.model_validate_json(source_result.model_dump_json())
        if (type(source_result_sha256) is not str or not _DIGEST.fullmatch(source_result_sha256)
            or canonical_sha256_v4(result) != source_result_sha256):
            raise ValueError('asset reuse source result digest mismatch')
        with _lease_context(_open_absolute_directory(source.asset_root, create=False)) as lease:
            try:
                _read_file_at(lease.fd, ('recovery.json',))
            except ArtifactBindingError as error:
                if not _missing(error):
                    raise
            else:
                raise ValueError('asset reuse source has recovery evidence')
            lease.assert_intact()
        tx = result.transaction_evidence
        if (tx.status != 'complete' or tx.run_id != source.identity.run_id
            or tx.transaction_id != source.identity.revision_id or tx.transaction_root != str(source.asset_root)
            or tx.journal_path != str(source.asset_root / 'recovery.json')):
            raise ValueError('asset reuse transaction evidence invalid')
        by_id = {d.directive_id: d for d in old_directives}
        items, missing = result.manifest.items, result.unresolved_optional_assets
        resolved_ids = tuple(i.directive_id for i in items)
        missing_ids = tuple(i.directive_id for i in missing)
        if (len(set(missing_ids)) != len(missing_ids) or set(resolved_ids) & set(missing_ids)
            or set(resolved_ids) | set(missing_ids) != set(by_id)
            or resolved_ids != tuple(d.directive_id for d in old_directives if d.directive_id in resolved_ids)
            or missing_ids != tuple(d.directive_id for d in old_directives if d.directive_id in missing_ids)
            or tx.resolved_directive_ids != resolved_ids or tx.unresolved_optional_directive_ids != missing_ids):
            raise ValueError('asset reuse directive partition invalid')
        for entry in missing:
            if by_id[entry.directive_id].required or entry.page_id != by_id[entry.directive_id].page_id:
                raise ValueError('asset reuse unresolved directive invalid')
        snapshots = tuple(_validate_item(item, by_id[item.directive_id], source) for item in items)
        if tuple(d.model_dump(mode='json') for d in old_directives) != tuple(d.model_dump(mode='json') for d in new_directives):
            return None
        relative = tuple(Path(i.local_path).relative_to(source.asset_root) for i in items)
        if len(set(relative)) != len(relative):
            raise ValueError('asset reuse paths are duplicated')
        marker = canonical_json_v4({'source_result': result.model_dump(mode='json'),
            'source_directives': [d.model_dump(mode='json') for d in old_directives],
            'target_identity': {'run_id': target.identity.run_id, 'candidate_id': target.identity.candidate_id,
                                'revision_id': target.identity.revision_id}}).encode()
        with _lease_context(_open_absolute_directory(target.asset_root, create=False)) as lease:
            tree = fingerprint_directory_at(lease.fd)
            files = {entry.relative_path for entry in tree.entries if entry.kind == 'file'}
            allowed = {_MARKER, *(path.as_posix() for path in relative)}
            if files - allowed or (_MARKER not in files and files):
                raise ValueError('asset reuse target contains unbound evidence')
            try:
                _read_file_at(lease.fd, ('recovery.json',))
            except ArtifactBindingError as error:
                if not _missing(error):
                    raise
            else:
                raise ValueError('asset reuse target has conflicting recovery evidence')
            try:
                existing = _read_file_at(lease.fd, (_MARKER,))
            except ArtifactBindingError as error:
                if not _missing(error):
                    raise
                # Refuse to adopt a pre-existing target file without transaction evidence.
                for path in relative:
                    try:
                        _read_file_at(lease.fd, path.parts)
                    except (ArtifactBindingError, ValueError) as error:
                        if _missing(error):
                            continue
                        raise
                    raise ValueError('asset reuse target has unbound existing file')
                _atomic_write_at(lease.fd, (_MARKER,), marker)
            else:
                if existing.link_count != 1 or existing.raw != marker:
                    raise ValueError('asset reuse target evidence conflicts')
            for path, raw, item in zip(relative, snapshots, items, strict=True):
                try:
                    _atomic_write_at(lease.fd, path.parts, raw)
                except ArtifactBindingError as error:
                    if not isinstance(error.__cause__, FileExistsError):
                        raise
                    # No-replace failure is recoverable only after exact no-follow verification.
                    try:
                        existing = _read_file_at(lease.fd, path.parts)
                    except Exception:
                        raise error
                    if existing.link_count != 1 or existing.sha256 != item.sha256 or existing.raw != raw:
                        raise ValueError('asset reuse target bytes conflict') from error
            for path, raw, item in zip(relative, snapshots, items, strict=True):
                verified = _read_file_at(lease.fd, path.parts)
                if verified.link_count != 1 or verified.sha256 != item.sha256 or verified.raw != raw:
                    raise ValueError('asset reuse target verification failed')
            lease.assert_intact()
        revalidate_artifact_paths(source)
        revalidate_artifact_paths(target)
        copied = tuple(i.model_copy(update={'local_path': str(target.asset_root / p),
            'run_id': target.identity.run_id, 'transaction_id': target.identity.revision_id})
            for i, p in zip(items, relative, strict=True))
        return AssetResolutionResult(manifest=AssetManifest(items=copied), unresolved_optional_assets=missing,
            transaction_evidence=AssetTransactionEvidence(run_id=target.identity.run_id,
                transaction_id=target.identity.revision_id, transaction_root=str(target.asset_root),
                journal_path=str(target.asset_root / 'recovery.json'), status='complete',
                resolved_directive_ids=resolved_ids, unresolved_optional_directive_ids=missing_ids))
    except (ArtifactBindingError, OSError, TypeError, KeyError) as error:
        raise ValueError('asset reuse input or bytes invalid') from error
