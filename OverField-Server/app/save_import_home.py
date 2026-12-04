"""Validate and restore the exporting player's home layout."""
from collections import Counter

from private_furniture_catalog import MISSING_FURNITURE_MODELS
from proto import net_pb2 as pb
from save_import_data import HOME_LIMIT
from utils import db
from utils.res_loader import res


def validate(data):
    from save_import_gameplay import number, row, rows

    items = res.index("Item", "item")
    furniture = res.index("HomeItem", "home_item", "item_i_d")
    seen = set()
    result = []
    for entry in rows(data, HOME_LIMIT):
        if isinstance(entry, list) and len(entry) == 7:
            source, template, x, y, z, rotation_y, layer = entry
            pos, rotation = [x, y, z, 0], [0, rotation_y, 0, 0]
        else:
            source, template, pos, rotation, layer = row(entry, 5)
        if not number(source, (1 << 63) - 1) or source in seen:
            raise ValueError("invalid or duplicate furniture instance")
        seen.add(source)
        number(template, 0xffffffff)
        number(layer, 0xffff)
        for vector in (pos, rotation):
            x, y, z, places = row(vector, 4)
            if not all(type(axis) is int and -(1 << 31) <= axis < (1 << 31) for axis in (x, y, z)):
                raise ValueError("invalid furniture geometry")
            number(places, 9)
        if (furniture.get(template, {}).get("path")
                and items.get(template, {}).get("new_bag_item_tag") == pb.EBagItemTag_Furniture):
            result.append([source, template, pos, rotation, layer])
    return result


def restore(player, channel, layout):
    from private_channels import HOME, bag_adjust, tally
    from private_garden_actions import fresh_id

    for template, count in Counter(entry[1] for entry in layout).items():
        raw = db.get_item_detail(player, template)
        available = pb.ItemDetail.FromString(raw).main_item.base_item.num if raw else 0
        if template in MISSING_FURNITURE_MODELS:
            # Imported stacks describe total ownership, including placed copies.
            # If the bag capture omitted it, preserve the copies known from the layout.
            if count > available:
                bag_adjust(player, template, count - available)
        else:
            bag_adjust(player, template, -min(available, count))
    for _, template, pos, rotation, layer in layout:
        if template in MISSING_FURNITURE_MODELS:
            continue
        fid = fresh_id(player, HOME, channel)
        item = pb.FurnitureDetailsInfo(furniture_id=fid, furniture_item_id=template, layer_num=layer)
        item.pos.x, item.pos.y, item.pos.z, item.pos.decimal_places = pos
        item.rotation.x, item.rotation.y, item.rotation.z, item.rotation.decimal_places = rotation
        db.set_furniture(HOME, channel, player, fid, item.SerializeToString())
    tally(player, channel=channel)
