from functools import partial

from private_inventory import page
from private_request import handler

Handler = handler("GetPet", partial(page, kind="pet"))
