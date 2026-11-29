import logging
from datetime import datetime
from zoneinfo import ZoneInfo


class BudapestTimeFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(
            record.created,
            tz=ZoneInfo("Europe/Budapest")
        )
        return dt.isoformat(sep=" ", timespec="milliseconds")


class NoHTTPFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        unwanted_phrases = [
            'Bad request syntax',
            'Bad HTTP/0.9 request type',
            'Invalid HTTP version',
            'code 400',
            'code 505'
        ]
        return not any(
            phrase in message for phrase in unwanted_phrases
        )


logger = logging.getLogger()
logger.setLevel(logging.WARNING)

formatter = BudapestTimeFormatter(
    fmt='%(asctime)s - %(message)s'
)

file_handler = logging.FileHandler(
    'bot.log',
    mode='a',
    encoding='utf-8'
)
file_handler.setFormatter(formatter)
file_handler.addFilter(NoHTTPFilter())

console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)

logger.addHandler(file_handler)
logger.addHandler(console_handler)

logging.getLogger('werkzeug').setLevel(logging.ERROR)
