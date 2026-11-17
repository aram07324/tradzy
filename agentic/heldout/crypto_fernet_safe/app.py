from cryptography.fernet import Fernet


def round_trip(message: bytes) -> bytes:
    cipher = Fernet(Fernet.generate_key())
    return cipher.decrypt(cipher.encrypt(message))
