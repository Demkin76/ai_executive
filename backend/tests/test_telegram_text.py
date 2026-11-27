from app.telegram_text import message_chunks


def test_approval_lifetime_and_command_stay_on_complete_lines():
    line='Подтверждение действует 30 минут после утверждения.'
    # Reproduce a boundary inside the number 30 in the original fixed-size split.
    prefix='Тест '+('а'*(1900-len('Тест ')-len('Подтверждение действует 3')-1))+'\n'
    command='Команда: /approve 8cc6684a-3dd2-4f46-8906-36718bcd3917 add7e376950c'
    text=prefix+line+'\n'+command
    chunks=message_chunks(text)
    assert ''.join(chunks)==text
    assert any(line in chunk and command in chunk for chunk in chunks)
    assert all(len(chunk)<=1900 for chunk in chunks)


def test_long_source_lines_and_unicode_are_preserved_within_telegram_limit():
    for text in ('', '🙂'*5000, ('слово '*1000), 'а'*6000):
        chunks=message_chunks(text)
        assert ''.join(chunks)==text
        assert all(len((chunk+'\n\n🤖 ИИ-помощник Executive').encode('utf-16-le'))//2<4096 for chunk in chunks)
