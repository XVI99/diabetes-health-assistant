"""Decode only the JSON answer string as real model chunks arrive."""

import re


class AnswerJSONStream:
    def __init__(self):
        self.buffer = ""
        self.start = None
        self.position = 0
        self.closed = False

    def feed(self, text):
        self.buffer += text
        if len(self.buffer) > 64000:
            raise ValueError("Model stream exceeded its bound")
        if self.start is None:
            match = re.search(r'"answer"\s*:\s*"', self.buffer)
            if match is None:
                return ""
            self.start = self.position = match.end()
        result = []
        escapes = {
            '"': '"',
            "\\": "\\",
            "/": "/",
            "b": "\b",
            "f": "\f",
            "n": "\n",
            "r": "\r",
            "t": "\t",
        }
        while not self.closed and self.position < len(self.buffer):
            char = self.buffer[self.position]
            if char == '"':
                self.closed = True
                break
            if char != "\\":
                result.append(char)
                self.position += 1
                continue
            if self.position + 1 >= len(self.buffer):
                break
            escaped = self.buffer[self.position + 1]
            if escaped == "u":
                if self.position + 6 > len(self.buffer):
                    break
                code = int(self.buffer[self.position + 2 : self.position + 6], 16)
                consumed = 6
                if 0xD800 <= code <= 0xDBFF:
                    if self.position + 12 > len(self.buffer):
                        break
                    tail = self.buffer[self.position + 6 : self.position + 12]
                    if not tail.startswith("\\u"):
                        raise ValueError("Invalid JSON surrogate")
                    digits = tail[2:]
                    low = int(digits, 16)
                    if not 0xDC00 <= low <= 0xDFFF:
                        raise ValueError("Invalid JSON surrogate")
                    code = 0x10000 + ((code - 0xD800) << 10) + low - 0xDC00
                    consumed = 12
                elif 0xDC00 <= code <= 0xDFFF:
                    raise ValueError("Invalid JSON surrogate")
                result.append(chr(code))
                self.position += consumed
            elif escaped in escapes:
                result.append(escapes[escaped])
                self.position += 2
            else:
                raise ValueError("Invalid JSON escape")
        return "".join(result)
