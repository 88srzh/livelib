**Как использовать?**

1. Откройте https://chimildic.github.io/livelib-backup/, указать свой логин, выбрать нужные полки и скачать JSON или CSV.
2. Запустите конвертер, он сгенерирует файл с выбранной полки:

  `python3 livelib2obsidian.py books.json -o ~/Vault/Книги --index`

3. Поместите сниппет в обсидиан:

  `cp wide-table.css ~/Vault/.obsidian/snippets/`

4. Затем Настройки → Оформление → Фрагменты CSS → кнопка обновления списка → включить переключатель у wide-table.
5. Остальные полки можно выгрузить через комманду, например:

  `python3 livelib2obsidian.py not_finished.json -o ~/Vault/Книги --status "не дочитал" --index`

Скрипт добавит указанные полки.

