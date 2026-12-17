/**
 * "Fields to update" choices for the HMI CSV tag import.
 *
 * The keys must match CSV_UPDATE_GROUPS in backend/app/services/tag_io.py,
 * which says which tag settings each choice updates.
 * backend/tests/unit/test_tag_io_fields.py checks that the two lists match,
 * so a new tag setting also gets a choice here.
 */
export const HMI_CSV_UPDATE_FIELDS: { key: string; label: string }[] = [
  { key: 'display_name', label: 'Display Name' },
  { key: 'description', label: 'Description' },
  { key: 'data_type', label: 'Data Type' },
  { key: 'access_mode', label: 'Access Mode' },
  { key: 'address', label: 'Address' },
  { key: 'engineering_units', label: 'Units' },
  { key: 'limits', label: 'Format & Limits' },
  { key: 'trending', label: 'Trending' },
  { key: 'alarms', label: 'Alarms' },
  { key: 'simulation', label: 'Simulation' },
  { key: 'enum_mapping', label: 'Enum Mapping' },
  { key: 'visibility', label: 'Visibility' },
  { key: 'labels', label: 'Labels' },
];

/** Choices for the PLC imports (CODESYS XML, RSLogix 500). */
export const PLC_UPDATE_FIELDS: Record<'codesys_xml' | 'rslogix500', { key: string; label: string }[]> = {
  codesys_xml: [
    { key: 'display_name', label: 'Display Name' },
    { key: 'data_type', label: 'Data Type' },
    { key: 'access_mode', label: 'Access Mode' },
    { key: 'address', label: 'Address' },
    { key: 'enum_mapping', label: 'Enum Mapping' },
  ],
  rslogix500: [
    { key: 'display_name', label: 'Display Name' },
    { key: 'data_type', label: 'Data Type' },
    { key: 'access_mode', label: 'Access Mode' },
    { key: 'address', label: 'Address' },
  ],
};

/** Every choice starts ticked. */
export const DEFAULT_UPDATE_FIELD_KEYS: string[] = [
  ...new Set([...HMI_CSV_UPDATE_FIELDS, ...PLC_UPDATE_FIELDS.codesys_xml].map(f => f.key)),
];
