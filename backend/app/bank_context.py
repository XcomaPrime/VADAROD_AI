from collections import OrderedDict
from uuid import UUID


last_reason: OrderedDict[UUID, str] = OrderedDict()


def remember_reason(session_id: UUID | None, reason: str):
    if session_id is not None:
        last_reason[session_id] = reason
        last_reason.move_to_end(session_id)
        if len(last_reason) > 128:
            last_reason.popitem(last=False)


def explain(session_id: UUID | None):
    return last_reason.get(session_id, "В этой сессии пока нет банковского результата. Сначала выполните поиск, повтор или прогноз.")
