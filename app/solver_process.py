"""Keep native solver failures outside the window and storage process."""
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile


class DaySolverUnavailable(ValueError):
    pass


def isolated():
    return os.environ.get('SCHEDULE_SOLVER_WORKER')!='1'


def calculate(kind, payload):
    with tempfile.TemporaryDirectory(prefix='schedule-calc-') as folder:
        source=Path(folder)/'input.json';target=Path(folder)/'output.json'
        source.write_text(json.dumps({'kind':kind,'payload':payload},ensure_ascii=False),encoding='utf-8')
        command=[sys.executable]
        if not getattr(sys,'frozen',False):command+=['-S',str(Path(__file__).resolve().parents[1]/'launch.py')]
        command+=['--solver-worker',str(source),str(target)]
        try:
            resources=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[1]))
            process=subprocess.run(command,timeout={'day':30,'day-variants':150,'annual':60,'base-repair':55,
                                                    'base-multi-move':75,'speech':170}.get(kind,30),
                                   cwd=resources if kind=='speech' else None,
                                   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),capture_output=True)
            if process.returncode or not target.exists():
                logging.error('Solver worker failed: code=%s stderr=%r',process.returncode,process.stderr[-2000:])
                if kind=='file-save':raise ValueError('Сохранение прервалось. Попробуйте другую папку или повторите сохранение.')
                if kind=='speech':raise ValueError('Голосовой ввод прервался. Повторите запись или введите просьбу текстом.')
                if kind in ('day','day-variants'):raise DaySolverUnavailable('Подбор расписания был прерван.')
                raise ValueError('Расчёт прервался. Ваше расписание сохранено. Попробуйте выполнить подбор ещё раз; если ошибка повторится, закройте и снова откройте приложение.')
            result=json.loads(target.read_text(encoding='utf-8'))
            if 'error' in result:
                logging.error('Solver worker error: %s',result['error'])
                if kind=='file-save':raise ValueError('Не удалось сохранить файл. Выберите другую папку и повторите сохранение.')
                if kind=='speech':raise ValueError('Не удалось включить голосовой ввод. Повторите запись или переустановите приложение свежим установщиком.')
                if kind in ('day','day-variants'):raise DaySolverUnavailable('Подбор расписания был прерван.')
                raise ValueError('Не удалось рассчитать расписание. Текущее расписание не изменено. Проверьте учебный план и ограничения.')
            return result['result']
        except subprocess.TimeoutExpired as exc:
            logging.error('Calculation timed out: kind=%s stderr=%r',kind,(exc.stderr or b'')[-2000:])
            if kind in ('day','day-variants'):raise DaySolverUnavailable('Подбор расписания занял слишком много времени.') from None
            if kind=='speech':raise ValueError('Распознавание заняло слишком много времени. Попробуйте более короткую запись.') from None
            if kind=='file-save':raise ValueError('Папка слишком долго не отвечает. Сохранение остановлено; выберите папку на этом компьютере и повторите.') from None
            raise ValueError('Расчёт не завершился вовремя. Текущее расписание сохранено. Попробуйте подобрать изменения только на один день.') from None


def worker(source,target):
    os.environ['SCHEDULE_SOLVER_WORKER']='1'
    import traceback
    try:
        request=json.loads(Path(source).read_text(encoding='utf-8'))
        if request['kind']=='annual':
            from .annual import build_week
            result=build_week(**request['payload'])
        elif request['kind']=='day':
            from .repair_constraints import solve_day
            result=solve_day(**request['payload'])
        elif request['kind']=='day-variants':
            from .ai_planner import variants
            result=variants(**request['payload'])
        elif request['kind']=='base-assignments':
            from .annual_edit import build_assignments
            try:result=build_assignments(**request['payload'])
            except ValueError as exc:result={'message':str(exc)}
        elif request['kind']=='base-repair':
            from .annual_repair import rearrangements
            try:result=rearrangements(**request['payload'])
            except ValueError as exc:result={'message':str(exc)}
        elif request['kind']=='base-multi-move':
            from .annual_repair import batch_rearrangements
            try:result=batch_rearrangements(**request['payload'])
            except ValueError as exc:result={'message':str(exc)}
        elif request['kind']=='speech':
            from .speech import recognize
            try:result=recognize(**request['payload'])
            except ValueError as exc:result={'error':str(exc)}
        elif request['kind']=='file-save':
            from .file_save import worker_save
            result=worker_save(**request['payload'])
        else:raise ValueError('Unknown calculation')
        response={'result':result}
    except Exception:response={'error':traceback.format_exc()}
    Path(target).write_text(json.dumps(response,ensure_ascii=False),encoding='utf-8')
