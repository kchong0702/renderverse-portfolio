class RunLost(Exception):
    pass


class HarnessGivenUp(Exception):
    pass


__all__ = ["HarnessGivenUp", "RunLost"]
