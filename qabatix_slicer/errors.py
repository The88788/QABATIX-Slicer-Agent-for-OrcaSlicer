"""Ошибки агента. Тексты уходят в CRM и в лог, поэтому — по-русски и без путей."""


class JobError(Exception):
    """Задание нельзя принять: неверные данные (ответ 400)."""


class TooLarge(JobError):
    """Файл больше допустимого размера (ответ 413)."""


class QueueFull(Exception):
    """Очередь заданий заполнена (ответ 503)."""


class SliceError(Exception):
    """Слайсер не смог нарезать файл."""

    def __init__(self, message: str, log_tail: str = "", code: int | None = None,
                 failure: dict | None = None) -> None:
        super().__init__(message)
        self.log_tail = log_tail
        self.code = code  # код завершения слайсера, если он завершился сам
        self.failure = failure  # причина отдельными полями (slicer.read_failure)
