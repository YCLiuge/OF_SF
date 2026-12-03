"""Atomic inventory changes for native gameplay commands on the host's connection."""
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_item


class Rejected(ValueError):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


class StackChanges:
    """Validate projected balances and commit their deltas to current inventory."""
    def __init__(self, player):
        self.player = player
        self.items = {}
        self.initial = {}

    def read(self, template, *, debit=False):
        raw = db.get_item_detail(self.player, template)
        if not raw and debit:
            raise Rejected(pb.StatusCode_ITEM_NOT_ENOUGH)
        item = pb.ItemDetail.FromString(raw) if raw else make_item(template, 0, self.player)
        if not item or not item.main_item.HasField("base_item"):
            raise Rejected(pb.StatusCode_CFG_NOT_FOUND)
        return item

    @staticmethod
    def apply(item, delta):
        balance = item.base_item.num + delta
        if balance < 0:
            raise Rejected(pb.StatusCode_ITEM_NOT_ENOUGH)
        if balance > 0xffffffff:
            raise Rejected(pb.StatusCode_Item_Get_Fail)
        item.base_item.num = balance

    def change(self, template, delta):
        if template not in self.items:
            item = self.read(template, debit=delta < 0)
            self.items[template] = item
            self.initial[template] = item.main_item.base_item.num
        item = self.items[template].main_item
        self.apply(item, delta)
        return item

    def flush(self, notice):
        updated = {}
        for template, staged in self.items.items():
            delta = staged.main_item.base_item.num - self.initial[template]
            current = self.read(template, debit=delta < 0)
            self.apply(current.main_item, delta)
            updated[template] = current
        for template, item in updated.items():
            db.set_item_detail(self.player, item.SerializeToString(), template)
            self.items[template].CopyFrom(item)
            self.initial[template] = item.main_item.base_item.num
            notice.items.add().CopyFrom(item)


def grant_typed(player, template, quantity, rewards, pack, *, balances=None):
    """Deliver instance/role rewards or apply the existing stacked-item settlement path."""
    from utils.res_loader import res
    import private_shop as shop
    tag = res.index("Item","item")[template]["new_bag_item_tag"]
    if tag == pb.EBagItemTag_Card:
        from private_gacha import award
        for _ in range(quantity):
            award(player, template, rewards.add(), pack, balances=balances)
    elif tag == pb.EBagItemTag_Inscription:
        raw = db.get_item_detail(player, template)
        item = pb.ItemDetail.FromString(raw) if raw else make_item(template, 1, player)
        if item is None or not item.main_item.HasField("inscription") or item.main_item.inscription.inscription_id != template:
            raise Rejected(pb.StatusCode_CFG_NOT_FOUND)
        if not raw:
            db.set_item_detail(player, item.SerializeToString(), item_id=template)
            pack.items.add().CopyFrom(item)
        rewards.add().CopyFrom(item)
    elif tag == pb.EBagItemTag_Fashion and shop.already_owned(player, template, tag):
        rewards.add().CopyFrom(shop.balance(player, template))
    elif balances is not None and tag not in shop.INSTANCE_TAGS and tag != pb.EBagItemTag_Fashion:
        total = balances.change(template, quantity)
        delta = rewards.add().main_item
        delta.CopyFrom(total)
        delta.base_item.num = quantity
    else:
        delivery = pb.ShopBuyRsp()
        shop.award(player, {template:quantity}, delivery, pack)
        rewards.extend(delivery.items)


class GameplayWrite:
    def __init__(self, player):
        self.balances = StackChanges(player)
        self.pack = pb.PackNotice(status=pb.StatusCode_OK)
        self.notices = []
        self.after_commit = []

    def grant(self, amounts, rewards):
        """Append typed prize deltas; retain final balances for the committed inventory notice."""
        for template,quantity in amounts.items():
            grant_typed(self.balances.player, template, quantity, rewards, self.pack, balances=self.balances)



def run(session, request, response, operation):
    """Keep partial replies, notifications and runtime callbacks out of failed commands."""
    conn = db.conn
    # Reserve storage before any balance read so a separate SQLite writer
    # cannot commit into this gameplay transaction's read snapshot.
    db.reserve_inventory_write()
    conn.execute("SAVEPOINT gameplay_write")
    pending = GameplayWrite(session.player_id)
    result = type(response)()
    try:
        status = operation(session, request, result, pending)
        if status != pb.StatusCode_OK:
            raise Rejected(status)
        pending.balances.flush(pending.pack)
    except BaseException as error:
        conn.execute("ROLLBACK TO gameplay_write")
        conn.execute("RELEASE gameplay_write")
        if isinstance(error, Rejected):
            return error.status
        raise
    conn.execute("RELEASE gameplay_write")
    response.CopyFrom(result)
    if pending.pack.items:
        session.send(MsgId.PackNotice, pending.pack, 0)
    for msg_id, notice in pending.notices:
        session.send(msg_id, notice, 0)
    session.commit_callbacks.extend(pending.after_commit)
    return pb.StatusCode_OK
