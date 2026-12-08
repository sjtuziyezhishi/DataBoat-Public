"""Install an exact candidate into an existing local FineReport project, never overwrite."""
import hashlib
import os
from pathlib import Path,PurePosixPath
import tempfile


def install_candidate(candidate, reportlets, template, expected_sha256):
    root=Path(reportlets).resolve();relative=PurePosixPath(template)
    if (not root.is_dir() or relative.is_absolute() or '..' in relative.parts or
        '\\' in template or ':' in template or not template.endswith('.cpt')):
        raise ValueError('Invalid existing FineReport reportlets directory or template path')
    target=(root/template).resolve()
    if not target.is_relative_to(root):raise ValueError('Native template escapes reportlets directory')
    content=Path(candidate).read_bytes()
    if hashlib.sha256(content).hexdigest()!=expected_sha256:raise ValueError('Native candidate fingerprint mismatch')
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest()!=expected_sha256:
            raise ValueError('Native template already contains a different candidate; use a new version path')
    else:
        descriptor,temporary=tempfile.mkstemp(prefix='.review-candidate-',dir=target.parent)
        temporary=Path(temporary)
        try:
            with os.fdopen(descriptor,'wb') as stream:
                stream.write(content);stream.flush();os.fsync(stream.fileno())
            # Atomic no-clobber publication; no partially written CPT is exposed.
            try:os.link(temporary,target)
            except FileExistsError:
                if hashlib.sha256(target.read_bytes()).hexdigest()!=expected_sha256:
                    raise ValueError('Native template concurrently received a different candidate') from None
        finally:temporary.unlink(missing_ok=True)
    return {'template':template,'sha256':expected_sha256,'installed_path':str(target),
            'native_render_verified':False,'business_database_accessed':False}
