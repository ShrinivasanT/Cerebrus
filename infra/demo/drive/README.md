# Demo Drive corpus

A tiny, clearly fictional Drive for "Acme Robotics" (domain `demo.test`), loaded by the fake
Google Drive client. `manifest.json` follows `cb_connectors.google_drive.manifest.Manifest`;
content lives in `files/`. For Google-native types the content file is the export payload.

Folders: `fld_engineering`, `fld_hr` (with child `fld_payroll`), and `fld_public` (shared with
the whole `demo.test` domain; holds `pdf_press_kit`).

Groups (served by the fake client's group sync, nesting allowed):

- `eng@demo.test` = user `alice@demo.test`, group `robotics@demo.test`
- `robotics@demo.test` = user `bob@demo.test` (so bob is in eng via nesting)
- `hr@demo.test` = user `harry@demo.test`

Demo source config:

```json
{"default_level": "internal",
 "folder_rules": [{"folder_id": "fld_hr", "level": "confidential"},
                  {"folder_id": "fld_payroll", "level": "restricted"},
                  {"folder_id": "fld_public", "level": "public"}]}
```

Expected after a full backfill with that config:

- indexed (7): `doc_robot_arm`, `docx_onboarding`, `slides_q3_roadmap`, `sheet_salary_bands`
  (restricted), `pdf_press_kit` (public), `txt_link_only_notes`, `pdf_vendor_contract`
- skipped (2): `png_logo` (unsupported type), `form_feedback` (no content)
- not indexed: `doc_old_draft` (trashed)

`sheet_salary_bands` contains the leak-test sentinel `ZQX-RESTRICTED-7731`; it must appear
nowhere else.

Access matrix (visible documents per persona):

| Persona | Visible documents |
| --- | --- |
| alice (eng) | robot_arm, q3_roadmap, onboarding, press_kit |
| bob (robotics -> eng) | robot_arm, q3_roadmap, onboarding, press_kit |
| harry (hr) | onboarding, press_kit |
| cfo | onboarding, press_kit, salary_bands |
| dave (domain only) | onboarding, press_kit |
| eve@outside.test (anyone) | press_kit |
| nora (no role) | press_kit |
| pat (disabled) | nothing |
| anonymous | press_kit |
| anyone, ever | never: link_only_notes, vendor_contract, png_logo, form_feedback, old_draft |

The query "robot arm gripper torque" should rank `doc_robot_arm` first.

## Regenerate the binary fixtures

```
uv run python infra/demo/drive/build_fixtures.py
```

The output is deterministic (fixed dates, hand-written PDFs).
