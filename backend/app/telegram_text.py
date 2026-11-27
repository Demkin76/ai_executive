"""Conservative Telegram chunks preserving complete lines whenever possible."""


def message_chunks(text, limit=1900):
    chunks=[]
    while len(text)>limit:
        split=text.rfind('\n',0,limit)
        if split<1: split=text.rfind(' ',0,limit)
        end=split+1 if split>=1 else limit
        chunks.append(text[:end]);text=text[end:]
    if text or not chunks: chunks.append(text)
    return chunks
