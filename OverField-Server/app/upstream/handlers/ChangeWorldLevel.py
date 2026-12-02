from private_request import handler
from private_world_levels import change


Handler = handler("ChangeWorldLevel", change, replay=True)
