"""Спільний вигляд усіх файлів Excel: заголовок, шапка таблиці, рядки, назва файлу."""
import re

from django.http import HttpResponse
from django.utils.http import content_disposition_header
from xlsxwriter.workbook import Workbook

DATE = 'dd.mm.yyyy'
# колонки, спільні для списків товарів: (назва, ширина[, формат чисел або дат])
NUMBER = ('№', 6, '0')
NAME = ('Назва товару', 42)
PACKAGE = ('Пакування / Тести', 20)
CATEGORY = ('Категорія', 23)
REF = ('REF', 18)
SMN = ('SMN Code', 18)
LOT = ('LOT', 16)
COUNT = ('К-ть', 9, '#,##0')
EXPIRES = ('Тер.прид.', 13, DATE)


def product_cells(general, name='', ref=''):
    """Назва, пакування, категорія, REF, SMN. name і ref — для товару, якого вже немає в довіднику."""
    if general is None:
        return [name or 'Товар видалено з довідника', '', '', ref or '', '']
    return [general.name or '', general.package_and_tests or '', general.category.name if general.category else '',
            general.ref or '', general.SMN_code or '']


def totals_line(positions, units):
    return f'Позицій: {positions}, штук: {units}'


def row_height(*text_width_pairs, min_height=15, line_height=15):
    """Оцінка висоти рядка для переносу тексту в комірці (text, width_chars)."""
    lines = 1
    for text, width in text_width_pairs:
        if not text:
            continue
        width = max(width, 1)
        lines = max(lines, sum(max(1, (len(part) + width - 1) // width) for part in str(text).splitlines()))
    return min(max(lines * line_height, min_height), 150)


class Report:
    """Файл Excel як відповідь на запит: add_table() для кожного аркуша, наприкінці finish()."""

    def __init__(self, filename):
        # лапки, двокрапки й переноси рядків з назв організацій у назві файлу неможливі
        filename = re.sub(r'\s+', ' ', re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', filename)).strip()[:150]
        self.response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.response['Content-Disposition'] = content_disposition_header(True, filename + '.xlsx')
        # текст із бази лишається текстом, навіть якщо починається з «=» чи «http»
        self.book = Workbook(self.response, {
            'in_memory': True, 'strings_to_formulas': False, 'strings_to_urls': False})
        self._formats = {}
        self._sheet_names = set()

    def format(self, **properties):
        key = tuple(sorted(properties.items()))
        if key not in self._formats:
            self._formats[key] = self.book.add_format(properties)
        return self._formats[key]

    def cell(self, band=False, num_format=None, font_size=12):
        """Комірка таблиці; band — рядок із сірим тлом."""
        return self.format(
            font_size=font_size, valign='vcenter', text_wrap=True, border=1, border_color='#D4DCE8',
            bg_color='#E9EEF5' if band else '#FFFFFF', **({'num_format': num_format} if num_format else {}))

    def sheet(self, name):
        """Новий аркуш. Excel дозволяє до 31 символу, без []:*?/\\ і без повторів."""
        base = re.sub(r'[\[\]:*?/\\]+', ' ', name).strip(" '")[:31] or 'Аркуш'
        name, number = base, 1
        while name.lower() in self._sheet_names:
            number += 1
            name = f'{base[:31 - len(str(number)) - 1]} {number}'
        self._sheet_names.add(name.lower())
        sheet = self.book.add_worksheet(name.rstrip("'"))
        sheet.set_landscape()
        sheet.set_paper(9)   # A4
        sheet.fit_to_pages(1, 0)
        return sheet

    def heading(self, sheet, lines, widths):
        """Рядки над таблицею: [(title | info | np | blank, текст)]. Повертає номер наступного рядка."""
        sizes = {'title': 16, 'info': 14, 'np': 13}
        for row, (kind, text) in enumerate(lines):
            if kind == 'blank':
                sheet.set_row(row, 8)
                continue
            sheet.merge_range(row, 0, row, len(widths) - 1, text, self.format(
                font_size=sizes[kind], bold=kind == 'title', text_wrap=True, valign='top'))
            sheet.set_row(row, row_height((text, int(sum(widths) * 11 / sizes[kind])), line_height=19))
        return len(lines)

    def header(self, sheet, row, columns):
        """Шапка таблиці; колонки — (назва, ширина, ...)."""
        header_format = self.format(
            bold=True, font_size=11, font_color='#FFFFFF', bg_color='#4F6D9A', valign='vcenter', text_wrap=True,
            border=1, border_color='#3D5678')
        for col, (title, width, *_) in enumerate(columns):
            sheet.set_column(col, col, width)
            sheet.write_string(row, col, title, header_format)
        sheet.repeat_rows(row)   # шапка на кожній надрукованій сторінці
        if row < 10:   # довгий опис над таблицею, якби його закріпити, закрив би весь екран
            sheet.freeze_panes(row + 1, 0)

    def add_table(self, sheet_name, lines, columns, rows):
        """Аркуш із таблицею. Перша колонка — номер рядка, її додаємо тут."""
        columns = [NUMBER, *columns]
        sheet = self.sheet(sheet_name)
        top = self.heading(sheet, lines, [width for _, width, *_ in columns])
        self.header(sheet, top, columns)
        for number, values in enumerate(rows, start=1):
            for col, value in enumerate([number, *values]):
                num_format = columns[col][2] if len(columns[col]) > 2 else None
                cell = self.cell(number % 2 == 0, num_format)
                if value is None or value == '':
                    sheet.write_blank(top + number, col, None, cell)
                elif num_format:
                    sheet.write(top + number, col, value, cell)
                else:
                    sheet.write_string(top + number, col, str(value), cell)
        if rows:
            sheet.autofilter(top, 0, top + len(rows), len(columns) - 1)
        return sheet

    def finish(self):
        self.book.close()
        return self.response
