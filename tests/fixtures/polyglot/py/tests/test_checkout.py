from shop.checkout import Checkout, quick_total


def test_quick_total():
    assert quick_total(1) == 1.2


class TestCheckout:
    def test_label(self):
        assert Checkout().label
