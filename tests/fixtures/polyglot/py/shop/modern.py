from .checkout import Checkout, quick_total


def route(cmd):
    match cmd:
        case {"amount": a}:
            return quick_total(a)
        case _:
            return Checkout().total(0)


class Router:
    def go(self, cmd):
        match cmd:
            case _:
                return self.fallback(cmd)

    def fallback(self, cmd):
        return route(cmd)
