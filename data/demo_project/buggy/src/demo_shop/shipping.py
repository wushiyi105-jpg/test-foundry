MEMBER_FEE_MINOR = 300
STANDARD_FEE_MINOR = 500
FREE_SHIPPING_MINOR = 5_000


def shipping_fee(total_minor: int, member: bool = False) -> int:
    if total_minor < 0:
        raise ValueError("total_minor must be non-negative")
    if total_minor >= FREE_SHIPPING_MINOR:
        return 0
    return MEMBER_FEE_MINOR if member else STANDARD_FEE_MINOR
