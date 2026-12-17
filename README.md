# Alcovia Python Tool Service

## Run

Requires Python 3.10 or newer. No third-party packages are needed.

```sh
py -3 app.py
```

The service listens on `http://localhost:3000`. Set `PORT` to use another port.

Endpoints:

- `GET /tools`
- `POST /tools/<tool_name>`
- `POST /reset`

Run tests:

```sh
py -3 -m unittest discover -s tests -p "test_*.py"
```

## Decisions

- Uses `data/meta.json` as the current time.
- Teens access only themselves, parents only linked students, and coaches only assigned students.
- Public session and progress responses exclude internal notes and private contact fields.
- Progress supports both ISO and DD/MM/YYYY records.
- FAQ search excludes internal FAQs from teens and parents.
- The latest rescheduling FAQ policy is applied: at least 12 hours notice and at most three reschedules per calendar month.
- All action tools append JSON Lines records and send no external notifications.
