from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from private_equipment_presets import slots
from proto import net_pb2 as pb
from utils import db


@packet_handler(MsgId.GetAllCharacterEquipReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        pb.GetAllCharacterEquipReq.FromString(data)
        player = session.player_id
        rsp = pb.GetAllCharacterEquipRsp(status=pb.StatusCode_OK)
        expected = {}
        for blob in db.get_characters(player):
            for preset in pb.Character.FromString(blob).equipment_presets:
                for kind, _, instance in slots(preset):
                    expected.setdefault(instance, set()).add(kind)

        # Retail uses this response for the roster's preset instances. Unequipped
        # gear is delivered by the bag notices and type-specific inventory pages.
        if expected:
            placeholders = ",".join("?" for _ in expected)
            rows = db.conn.execute(
                f"""SELECT instance_id, item_detail_blob FROM items_s
                    WHERE player_id=? AND instance_id IN ({placeholders}) ORDER BY instance_id""",
                (player, *expected),
            )
            for instance, blob in rows:
                detail = pb.ItemDetail.FromString(blob)
                kind = detail.main_item.WhichOneof("item")
                if kind in expected[instance] and getattr(detail.main_item, kind).instance_id == instance:
                    rsp.items.append(detail)

        session.send(MsgId.GetAllCharacterEquipRsp, rsp, packet_id)
