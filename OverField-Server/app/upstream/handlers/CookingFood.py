"""Settle the cook-food recipe's actual materials and publish a success only after delivering the dish."""
from collections import Counter
import random

from proto import net_pb2 as pb
from private_crafts import base, note_cooking, payments, save_pack, stack, MAX_COUNT
from private_life_skills import crafting_probability
from private_request import handler
from utils.res_loader import res
from private_story_objectives import cooked
from utils import db
DARK_FOOD = 5013000


def prepare(session,req,rsp):
    pid=session.player_id
    food=res.index("Cooking","cook_food").get(req.food_id)
    if not food:
        return pb.StatusCode_CFG_NOT_FOUND
    life=base(pid,pb.LIFE_TYPE_Cooking)
    if life is None:
        life = pb.LifeBaseInfo(life_type=pb.LIFE_TYPE_Cooking, level=1)
    if food.get("cook_level",1) > life.level:
        return pb.StatusCode_LifeLvNotEnough
    db.reserve_inventory_write()
    formula=food.get("need_formula_item_i_d")
    if formula and (not (owned:=stack(pid,formula)) or not owned.main_item.base_item.num):
        return pb.StatusCode_ITEM_NOT_ENOUGH
    ingredients = Counter()
    for row in food.get("cook_food_items", ()):
        ingredients[row["food_item_i_d"]] += row["food_item_count"]
    costs = ingredients.copy()
    costs[food["need_item_i_d"]] += food["need_item_count"]
    changes,status=payments(pid,costs)
    if changes is None:
        return status
    kind = pb.LIFE_TYPE_Cooking
    result = rsp.life_common_result
    result.life_type = kind
    result.is_success = random.random() < crafting_probability(session, kind, food["successful_probability"])
    output = food["get_item_i_d"] if result.is_success else DARK_FOOD
    product = changes.get(output) or stack(pid, output)
    refund = ingredients.get(output, 0) if not result.is_success else 0
    if not product or product.main_item.base_item.num + refund >= MAX_COUNT:
        return pb.StatusCode_BAD_REQ
    if not result.is_success:
        for item, count in ingredients.items():
            changes[item].main_item.base_item.num += count
            result.skill_return_items.add(item_id=item, num=count)
    product.main_item.base_item.num += 1
    changes[output] = product
    delta = result.result_items.add()
    delta.CopyFrom(product)
    delta.main_item.base_item.num = 1
    save_pack(session, changes)
    note_cooking(session, food, life, output=output, succeeded=result.is_success, has_camp_fire=req.has_camp_fire)
    if result.is_success:
        from private_bless_tasks import record as prayer
        prayer(session, 22)
        cooked(session)
    return pb.StatusCode_OK


Handler = handler("CookingFood", prepare, replay=True)
