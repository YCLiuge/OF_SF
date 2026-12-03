from private_inventory import drop
from private_request import handler


Handler = handler("TempPackItemDrop", drop, replay=True)
