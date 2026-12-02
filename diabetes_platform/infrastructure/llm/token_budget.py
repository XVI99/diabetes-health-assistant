"""Local-only message accounting; never download a tokenizer during a request."""

from functools import lru_cache


class ByteUpperBound:
    # Conservative for byte-level BPE models such as Qwen, not provider usage.
    name = "utf8_bytes_plus_chat_allowance"
    exact = False

    def __call__(self, messages):
        return 32 + sum(len(m["content"].encode("utf-8")) + 32 for m in messages)


class LocalChatTokenizer:
    exact = True

    def __init__(self, directory):
        from transformers import AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(
            directory, local_files_only=True, trust_remote_code=False
        )
        self.name = "local_chat_template:" + self.tokenizer.name_or_path
        if not self.tokenizer.chat_template:
            raise ValueError("Configured context tokenizer needs a chat template")

    def __call__(self, messages):
        return len(
            self.tokenizer.apply_chat_template(
                messages, tokenize=True, add_generation_prompt=True, return_dict=False
            )
        )


@lru_cache(maxsize=4)
def context_counter(directory=""):
    # Invalid explicit configuration must fail, not switch counting conventions.
    return LocalChatTokenizer(directory) if directory else ByteUpperBound()
