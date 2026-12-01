

def test_a_request_with_its_own_reason_does_not_take_earlier_messages() -> None:
    """Live, 2026-12-01: "I just came in my cage" (22:08) became the reason of "Can I get a wear exemption for tomorrow? I have a PE class"."""
    from exemptions.service import gives_own_reason
    assert gives_own_reason("Can I get a wear exemption for tomorrow? I have a PE class")
    assert not gives_own_reason("Can I get a wear exemption?")
    assert not gives_own_reason("exemption please")
