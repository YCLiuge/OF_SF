from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from private_photos import PreparedUpload, active_show, upload_photo
from private_request import PreparedMutation, cached_mutation
from proto import net_pb2 as pb


@packet_handler(MsgId.UploadPhotoShareReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        request = data.request if isinstance(data, PreparedMutation) else pb.UploadPhotoShareReq.FromString(data)
        photo = request.photo if isinstance(request, PreparedUpload) else request
        key = active_show() if photo.is_activity else 0
        return cached_mutation(session, "UploadPhotoShare", data, packet_id, upload_photo, context=(key,))
