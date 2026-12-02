"""Checks for read-only standard-button action fields and spec rejection."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts/native'), str(ROOT / 'assets/pro-3.5-cli/scripts')]

from control_factory import edit_control, make_control, primitive_record
from mcgs_file import inspect_controls
from mcs_button_control import ButtonArchive


class StandardButtonActionReadback(unittest.TestCase):
    def test_readback_keeps_phase_and_legacy_fields_independent(self):
        standard = primitive_record('button')
        button = ButtonArchive.parse(standard)
        phases = button.metadata.properties
        phases.flags_down.items[7] = 0x80000002
        phases.texts_down.items[7].value = '变量探针'
        phases.ids_down.items[7] = 17
        phases.ids_up.items[7] = 23
        button.action_modes.items[7] = 4
        button.action_texts.items[7].value = '独立旧字段'
        button.action_ids.items[7] = 31
        record = button.to_record()
        before = record.payload

        result, = inspect_controls([(record.type_id, record.payload)])

        self.assertEqual(result['button_data_object_action'], {
            'slot_index': 7,
            'down': {'flags_raw_uint32': 0x80000002, 'text': '变量探针', 'id_raw_uint32': 17},
            'up': {'flags_raw_uint32': 0, 'text': '', 'id_raw_uint32': 23},
            'legacy': {'mode_raw_uint32': 4, 'text': '独立旧字段', 'id_raw_uint32': 31},
        })
        self.assertEqual(record.payload, before)

    def test_inspection_reports_unsupported_action_array_size(self):
        button = ButtonArchive.parse(primitive_record('button'))
        button.metadata.properties.flags_up.items.pop()
        record = button.to_record()

        result, = inspect_controls([(record.type_id, record.payload)])

        self.assertNotIn('button_data_object_action', result)
        self.assertIn('eight entries', result['button_data_object_action_unavailable'])

    def test_create_and_edit_reject_unverified_action_modes(self):
        standard = primitive_record('button')
        requested = {'data_object_action': {'mode': 'toggle', 'variable': 'Probe'}}
        variables = {'Probe': {'id': 17, 'kind': 1}}

        with self.assertRaisesRegex(ValueError, 'verified original-tool mode encodings'):
            make_control({'type': 'button', 'name': 'Probe', 'bounds': [10, 10, 90, 50],
                          **requested}, variables)
        with self.assertRaisesRegex(ValueError, 'verified original-tool mode encodings'):
            edit_control(standard.type_id, standard.payload, requested, variables)


if __name__ == '__main__':
    unittest.main()
