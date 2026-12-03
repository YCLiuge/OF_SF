from private_inventory import wear
from private_request import handler


Handler = handler("TempPackWearEquip", wear, replay=True)
