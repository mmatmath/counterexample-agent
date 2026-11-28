import csv
import hashlib
import json
from pathlib import Path
import statistics

from generate import render, tokens
from validate import expected, validate

ROOT = Path(__file__).resolve().parent
search = json.loads((ROOT / 'search.json').read_text())
environment = json.loads((ROOT / 'environment.json').read_text())
rows = list(csv.DictReader((ROOT / 'results.csv').open(encoding='utf-8', newline='')))


def values(selected, key):
    return [float(row[key]) for row in selected]


def median(selected, key):
    return statistics.median(values(selected, key))


def summary(selected):
    return f"{median(selected, 'cpu_seconds'):.3f} [{min(values(selected, 'cpu_seconds')):.3f}; {max(values(selected, 'cpu_seconds')):.3f}]"


controls = [row for row in rows if row['phase'] == 'final_control' and row['candidate'] == 'accepted_by_solution_ones']
baseline = median(controls, 'cpu_seconds')
text = [
    '# Исследование решения 9-3', '',
    'Цель эксперимента — найти допустимый вход с воспроизводимым WA, RE, TL или ML. '
    'Порог судьи составляет 4 с CPU, 10 с wall time, 256 МиБ памяти, 1 048 576 байт входа, '
    'до 1 000 000 запросов и до 5000 цифр в каждом числе.', '',
    '## Среда и методика', '',
    f"Процессор {environment['cpu']['Name']}. Архитектура {environment['architecture']}. "
    f"L2 {environment['cpu']['L2CacheSize']} КиБ, L3 {environment['cpu']['L3CacheSize']} КиБ. "
    f"Основной интерпретатор {environment['python'].splitlines()[0]}. "
    'Процессы закреплены за логическим процессором 2. Прогоны выполнялись последовательно. '
    'Порядок кандидатов и контрольных входов перемешивался с зафиксированным seed.', '',
    'Ввод и вывод направлены во временные файлы. Результаты характеризуют этот способ запуска '
    'на Windows. У судьи могут отличаться процессор, интерпретатор, частоты и организация ввода-вывода.', '',
    f"SHA256 неизменённого исходника `{environment['source_sha256']}` проверяется перед каждым замером. "
    'Измеряются user CPU time, system CPU time, их сумма, wall time, циклы процесса через '
    'QueryProcessCycleTime, page faults, PeakWorkingSetSize и PeakPagefileUsage. '
    'Память опрашивается каждые 20 мс с сохранением максимального зарегистрированного пика. '
    'Windows working set и commit указаны своими именами, перенос их значений на Linux RSS требует отдельного измерения.', '',
    'Счётчики instructions, IPC, branch misses и cache misses не получены. perf и PyPy не обнаружены. '
    'Данные о среде и интерпретаторах сохранены в environment.json. '
    'На компьютере обнаружена RTX 3070. Основное время поиска занимает исполнение оригинальной программы на CPU. '
    'Набор математических признаков содержит около 24 тысяч чисел Фибоначчи и строится на CPU.', '',
    'В CPython 3.12 sys.int_info сообщает 30 бит на внутренний разряд и 4 байта на разряд. '
    'Стандартный предел преобразования десятичной строки равен 4300 цифрам. '
    'Основные замеры выполнены с `-X int_max_str_digits=0`, поскольку судья уже принял 5000-значные числа. '
    'Локальный RE при стандартном пределе отмечен отдельным диагностическим запуском. '
    'Его статус не считается подтверждённым сбоем у судьи.', '',
    '## Поиск', '',
    f"Seed {search['seed']}. Проверено {len(search['screening'])} уникальных геномов на сокращённых входах. "
    f"Выполнено {search['arguments']['generations']} поколения мутаций. "
    'Мутации заменяют числа, добавляют и удаляют элементы повторяемой последовательности, '
    'меняют длину серий и порядок запросов. Функция отбора оценивает CPU-время на байт после вычитания '
    'медианной постоянной стоимости запуска. Контрольный вход включается между группами измерений. '
    'Промежуточный шум отсекается двумя полноразмерными прогонами 16 кандидатов, '
    f"затем отдельными {search['arguments']['repeats']} повторами десяти финалистов и трёх контролей. "
    'Это ограниченный эволюционный поиск, охват всех допустимых входов им не доказан.', '',
    'Ведущие нули, плюс, Unicode-цифры и дополнительные разделители исключены из генерации. '
    'Генератор использует канонические десятичные целые. Для вариантов записи доступ к независимому '
    'валидатору судьи отсутствует. Синтаксис и ограничения проверяются validate.py, '
    'ответы вычисляются независимым точным множеством чисел Фибоначчи и сверяются с выводом решения.', '',
    '## Финальные входы', '',
    f"Контроль с единицами дал {summary(controls)} с CPU. "
    'В скобках указаны минимум и максимум повторов. Все файлы .in дополнены точными ответами .out '
    'и воспроизводимыми геномами .json. Итоговые замеры используют исходный файл 9-3.py.', '',
    '| Тест | Байт | N | Yes / No | CPU, с [min; max] | К контролю | Пик working set, МиБ | Пик commit, МиБ | Механизм / мотив |',
    '| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | --- |',
]
for name, info in search['finalists'].items():
    data = (ROOT / info['file']).read_bytes()
    assert data == render(info['genome'])
    assert validate(data) == info['input']['queries']
    (ROOT / info['file']).with_suffix('.out').write_bytes(b'\n'.join(expected(data)) + b'\n')
    selected = [row for row in rows if row['phase'] == 'final' and row['candidate'] == name]
    assert len(selected) == search['arguments']['repeats'] and all(row['status'] == 'ok' for row in selected)
    pattern = [tokens()[index] for index in info['genome']['motif']]
    display = ', '.join(value if len(value) < 18 else f'{len(value.lstrip("-"))}-значное' for value in pattern)
    paired_wins = sum(float(a['cpu_seconds']) > float(b['cpu_seconds']) for a, b in zip(selected, controls))
    info['summary'] = {'median_cpu_seconds': median(selected, 'cpu_seconds'),
                       'median_user_seconds': median(selected, 'user_seconds'),
                       'median_system_seconds': median(selected, 'system_seconds'),
                       'median_wall_seconds': median(selected, 'wall_seconds'),
                       'median_cpu_cycles': median(selected, 'cpu_cycles'),
                       'cpu_min_seconds': min(values(selected, 'cpu_seconds')),
                       'cpu_max_seconds': max(values(selected, 'cpu_seconds')),
                       'relative_to_control': median(selected, 'cpu_seconds') / baseline,
                       'paired_wins': paired_wins, 'pairs': len(selected),
                       'peak_working_set_bytes': max(values(selected, 'peak_working_set_bytes')),
                       'peak_commit_bytes': max(values(selected, 'peak_commit_bytes'))}
    m = info['input']
    text.append(f"| {name} | {m['bytes']} | {m['queries']} | {m['yes']} / {m['no']} | {summary(selected)} | "
                f"{median(selected, 'cpu_seconds') / baseline:.3f}×, {paired_wins}/{len(selected)} пар | "
                f"{max(values(selected, 'peak_working_set_bytes'))/2**20:.1f} | "
                f"{max(values(selected, 'peak_commit_bytes'))/2**20:.1f} | {display}, серия {info['genome']['block']} |")

text += ['', '## Контрольная группа и версии Python', '',
         '| Интерпретатор | Вход / фаза | CPU, с [min; max] | Повторы |',
         '| --- | --- | --- | ---: |']
groups = {}
for row in rows:
    if row['phase'] in ('final_control', 'cross_version'):
        groups.setdefault((row['runtime'], row['candidate'], row['phase']), []).append(row)
for (runtime, name, phase), selected in groups.items():
    label = next((item['result']['version'].splitlines()[0] for item in environment['runtimes']
                  if Path(item['path']).resolve() == Path(runtime).resolve() and item['returncode'] == 0), runtime)
    text.append(f'| {label} | {name}, {phase} | {summary(selected)} | {len(selected)} |')

diagnostic = json.loads((ROOT / 'diagnostic-times.json').read_text())
single = diagnostic['single']
full = diagnostic['control_ones']
final_rows = [row for row in rows if row['phase'] in ('final', 'final_control')]
text += ['', f"Максимум среди основных финальных измерений — {max(values(final_rows, 'cpu_seconds')):.3f} с CPU, "
         f"{max(values(final_rows, 'wall_seconds')):.3f} с wall time, "
         f"{max(values(final_rows, 'peak_working_set_bytes'))/2**20:.1f} МиБ working set. "
         'Сводки user/system/wall/cycles каждого финалиста включены в search.json. '
         'Стабильное превышение контрольной медианы оценивается отдельно от отбора по шумному короткому запуску.', '',
         '## Причины затрат', '',
         f"В инструментированных диагностических копиях медиана предварительного вычисления составила "
         f"{statistics.median(v['preprocessing'] for v in full):.3f} с CPU, "
         f"обработка контрольных запросов — {statistics.median(v['queries'] for v in full):.3f} с CPU. "
         f"Таблица содержит {single[0]['fib_count']} чисел, максимум {single[0]['max_bucket']} на корзину. "
         f"Сумма размеров объектов таблицы по getsizeof составляет {single[0]['table_bytes']/2**20:.1f} МиБ. "
         'Это диагностические оценки, а финальные времена выше получены на неизменённом исходнике.', '',
         'CPython 3.12 использует KARATSUBA_CUTOFF=70 внутренних разрядов и удвоенный порог для квадратов. '
         'В запросах этого решения нет умножения двух произвольных больших чисел. Остаток от деления '
         'на 100000 проходит по пути одноразрядного делителя. Большие сравнения ограничены числом '
         'элементов корзины и проверкой знака и размера операндов. Повторное 10**5001 относится '
         'к постоянной предварительной части. Генератор включает соседей порогов 30-битных разрядов '
         'и 640 десятичных цифр. Переход CPython 3.12 к _pylong при чтении более 6000 десятичных цифр '
         'лежит за ограничением задачи в 5000 цифр. '
         '[Исходник PyLong](https://github.com/python/cpython/blob/v3.12.0/Objects/longobject.c)', '',
         'В input() CPython выполняет flush стандартного вывода. У исследуемого решения чтение '
         'чередуется с print, поэтому большое число коротких запросов создаёт много мелких операций '
         'вывода. У эталона ответы выводятся после чтения входа. '
         '[Исходник input](https://github.com/python/cpython/blob/v3.12.0/Python/bltinmodule.c)', '',
         'В дополнительном диагностическом эксперименте сравнивались только префиксы построения таблицы. '
         'В копии с заранее вычисленным 10**5001 медиана составила '
         f"{statistics.median(json.loads((ROOT/'constant-power-diagnostic.json').read_text())['hoisted_power_diagnostic']):.3f} с CPU, "
         'в исходном префиксе — '
         f"{statistics.median(json.loads((ROOT/'constant-power-diagnostic.json').read_text())['original_prefix']):.3f} с CPU. "
         'Пять повторов каждой копии выделяют стоимость повторного возведения в степень. '
         'Это диагностическое изменение не используется в финальных замерах. '
         'Эта постоянная стоимость возникает до чтения N и не управляется содержимым входа.', '',
         '## Ограничения результата', '',
         f"Всего в results.csv сохранено {len(rows)} измерений, включая сокращённые, контрольные, "
         'финальные, межверсионные и отдельно помеченные диагностические прогоны. '
         'Пустые поля диагностических строк обозначают метрики, которые в этих копиях не измерялись. '
         'Короткий отбор и инструментированные копии '
         'используются для исследования. Оценка TL и памяти опирается на финальные полноразмерные '
         'прогоны неизменённого исходника. Превышение локального порога само по себе требует проверки судьи. '
         'Конечный набор экспериментов не доказывает невозможность TL на всех входах и другой машине. '
         'При отсутствии устойчивого замедления кандидаты остаются исследовательскими тестами.', '',
         '## Воспроизведение', '',
         '```powershell', 'py -3.12 fuzzer.py',
         'py -3.12 generate.py tests/' + next(iter(search['finalists'])) + '.json regenerated.in',
         'py -3.12 validate.py regenerated.in --output regenerated.out',
         'py -3.12 benchmark.py regenerated.in --repeats 5', '```',
         'Имя генома в команде generate заменяется именем выбранного файла из tests/. '
         'Повторный запуск фуззера выполняется в отдельной копии каталога для раздельного журнала экспериментов.', '']
(ROOT / 'search.json').write_text(json.dumps(search, indent=2), encoding='utf-8')
(ROOT / 'report.md').write_text('\n'.join(text), encoding='utf-8')
print('report generated', len(rows), 'measurements', len(search['finalists']), 'finalists', flush=True)
