from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app import verify_signature


def test_valid_signature_is_accepted() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    message = b"approved transfer"
    signature = private_key.sign(
        message,
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.MAX_LENGTH,
        ),
        hashes.SHA256(),
    )
    assert verify_signature(private_key.public_key(), message, signature) is True
