from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BankUser:
    user_id: str
    username: str
    bank_client_id: int
    bank_user_id: int
    position_id: int
    roles: frozenset[str]
    sign_limit: str
    signature_level: str
    can_sign: bool
    phone: str = ""
