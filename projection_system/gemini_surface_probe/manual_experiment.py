"""Frozen L/C/R measurements and durable manual listening experiment records.

This module does not aim a speaker, play audio, or replace missing depth. Each
randomized block presents L, C and R once; completed or skipped trials are
committed atomically before the session advances to its next candidate.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import secrets
import tempfile


CANDIDATES = ('L', 'C', 'R')
PERCEIVED_SOURCES = ('object', 'speaker', 'wall_table', 'unclear')


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json_copy(value):
    """Reject non-JSON data and NaN rather than silently changing measurements."""
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _write_json_atomic(path, data, *, create=False):
    """Replace one complete JSON document; initial creation never overwrites."""
    path = Path(path)
    encoded = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    temporary = None
    reserved = False
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         prefix='.experiment-', suffix='.tmp',
                                         dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        if create:
            # Reserve the destination exclusively before replacing our own file.
            # A previously saved experiment must never be truncated or replaced.
            with path.open('x', encoding='utf-8'):
                pass
            reserved = True
        os.replace(temporary, path)
        temporary = None
        reserved = False
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if reserved:
            path.unlink(missing_ok=True)


class ExperimentSession:
    """One immutable frame/target with a balanced randomized L/C/R schedule."""

    def __init__(self, folder, data):
        self.folder = Path(folder)
        self._data = deepcopy(data)

    @classmethod
    def create(cls, folder, *, candidates, context, repetitions=3, seed=None):
        if type(repetitions) is not int or not 1 <= repetitions <= 30:
            raise ValueError('Repetitions must be an integer from 1 to 30.')
        if seed is not None and type(seed) is not int:
            raise ValueError('Random seed must be an integer or None.')
        if not isinstance(candidates, dict) or set(candidates) != set(CANDIDATES):
            raise ValueError('The frozen measurements must contain exactly L, C and R.')
        for name in CANDIDATES:
            measurement = candidates[name]
            if not isinstance(measurement, dict):
                raise ValueError(f'{name} must contain a measurement dictionary.')
            pixel = measurement.get('pixel')
            if (not isinstance(pixel, (list, tuple)) or len(pixel) != 2
                    or any(type(value) is not int or value < 0 for value in pixel)):
                raise ValueError(f'{name} needs an exact non-negative integer pixel pair.')
        if not isinstance(context, dict):
            raise ValueError('Experiment context must be a dictionary.')
        owned_candidates, owned_context = _json_copy(candidates), _json_copy(context)
        seed = secrets.randbits(64) if seed is None else seed
        generator = random.Random(seed)
        order = []
        for _ in range(repetitions):
            block = list(CANDIDATES)
            generator.shuffle(block)
            order.extend(block)
        now = _now()
        data = {
            'schema_version': 1, 'mode': 'manual_randomized_comparison',
            'created_at': now, 'updated_at': now, 'ended_at': None,
            'status': 'running', 'end_reason': None,
            'speaker_actuation': 'manual', 'repetitions': repetitions,
            'seed': seed, 'order': order,
            'randomization': {
                'method': 'independent_shuffled_LCR_blocks',
                'generator': 'python.random.Random',
                'candidates_per_block': 3,
                'description': 'Each consecutive block contains L, C and R once. Adjacent blocks may repeat a candidate.',
            },
            'candidates': owned_candidates, 'context': owned_context,
            'rating_scale': {
                'perceived_source': list(PERCEIVED_SOURCES),
                'object_voice_rating': {'min': 1, 'max': 5, 'min_label': 'not at all',
                                        'max_label': 'very strongly', 'meaning': 'Strength of the impression that the object is speaking'},
                'clarity_rating': {'min': 1, 'max': 5, 'min_label': 'unintelligible',
                                   'max_label': 'very clear', 'meaning': 'Speech clarity'},
            },
            'trials': [], 'pending_trial': {
                'sequence_index': 0, 'block': 1, 'candidate': order[0],
                'presented_at': now,
            },
        }
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(folder / 'experiment.json', data, create=True)
        return cls(folder, data)

    @property
    def active(self):
        return self.status == 'running'

    @property
    def completed(self):
        return self.status == 'completed'

    @property
    def status(self):
        return self._data['status']

    @property
    def current_candidate(self):
        return self._data['order'][self.current_index] if self.active else None

    @property
    def current_index(self):
        return len(self._data['trials'])

    @property
    def total(self):
        return len(self._data['order'])

    @property
    def data(self):
        return self.to_dict()

    def to_dict(self):
        """Never expose mutable references to the frozen snapshot or records."""
        return deepcopy(self._data)

    def _require_active(self):
        if not self.active:
            raise RuntimeError('This experiment has already ended; no further trial can be recorded.')

    def _commit(self, new_data):
        # Write first. A failed disk write must leave both the current candidate
        # and all in-memory ratings unchanged so the user can retry safely.
        _write_json_atomic(self.folder / 'experiment.json', new_data)
        self._data = new_data

    def record_trial(self, *, perceived_source, object_voice_rating, clarity_rating):
        self._require_active()
        if perceived_source not in PERCEIVED_SOURCES:
            raise ValueError('Perceived source must be object, speaker, wall_table or unclear.')
        for label, score in (('Object voice rating', object_voice_rating), ('Clarity rating', clarity_rating)):
            if type(score) is not int or not 1 <= score <= 5:
                raise ValueError(f'{label} must be an integer from 1 to 5.')
        return self._record('completed', perceived_source, object_voice_rating, clarity_rating, None)

    def skip_trial(self, reason='aiming_failed'):
        self._require_active()
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('A skipped trial needs a non-empty reason.')
        return self._record('skipped', None, None, None, reason)

    def _record(self, status, source, object_rating, clarity, reason):
        data = self.to_dict()
        now = _now()
        pending = data['pending_trial']
        trial = {
            **pending, 'recorded_at': now, 'status': status,
            'measurement': deepcopy(data['candidates'][pending['candidate']]),
            'speaker_actuation': 'manual', 'perceived_source': source,
            'object_voice_rating': object_rating, 'clarity_rating': clarity,
            'skip_reason': reason,
        }
        data['trials'].append(trial)
        data['updated_at'] = now
        following = len(data['trials'])
        if following == len(data['order']):
            data.update(status='completed', ended_at=now, end_reason='schedule_finished', pending_trial=None)
        else:
            data['pending_trial'] = {
                'sequence_index': following, 'block': following // 3 + 1,
                'candidate': data['order'][following], 'presented_at': now,
            }
        self._commit(data)
        return deepcopy(trial)

    def abort(self, reason='user_cancelled', status='aborted'):
        if status not in ('aborted', 'interrupted'):
            raise ValueError('End status must be aborted or interrupted.')
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('Ending an experiment needs a non-empty reason.')
        if not self.active:
            return False
        data = self.to_dict()
        now = _now()
        data.update(status=status, end_reason=reason, updated_at=now, ended_at=now)
        # Keep the pending presentation without inventing an evaluation. The
        # remaining schedule is still available in order[len(trials):].
        self._commit(data)
        return True
