from private_request import handler
from private_shop import buy


Handler = handler("ShopBuy", buy, replay=True)
