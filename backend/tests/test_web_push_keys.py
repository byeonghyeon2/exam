import base64

import pytest

from scripts.create_web_push_keys import create_keys


def test_generated_identity_is_exclusive_and_returns_only_public_material(tmp_path):
    pytest.importorskip('py_vapid')
    path = tmp_path / 'private.pem'
    result = create_keys(path)
    assert set(result) == {'private_key_file', 'public_key'}
    assert len(base64.urlsafe_b64decode(result['public_key'] + '==')) == 65
    assert path.exists()
    assert 'PRIVATE' not in result['public_key']
    original_size = path.stat().st_size
    with pytest.raises(FileExistsError):
        create_keys(path)
    assert path.stat().st_size == original_size
