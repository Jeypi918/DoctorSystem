import sqlite3
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User

from .models import EmdDoctor


LINKS_DB_PATH = Path(
    getattr(settings, 'DOCTOR_ACCOUNT_LINKS_DB', settings.BASE_DIR / 'doctor_account_links.sqlite3')
)


def _connect():
    LINKS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(LINKS_DB_PATH), timeout=30)
    connection.execute(
        '''
        CREATE TABLE IF NOT EXISTS doctor_account_links (
            doctor_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL,
            doctor_name TEXT NOT NULL DEFAULT '',
            prcno TEXT NOT NULL DEFAULT '',
            email TEXT NOT NULL DEFAULT ''
        )
        '''
    )
    connection.execute(
        '''
        CREATE TABLE IF NOT EXISTS doctor_account_link_state (
            name TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        '''
    )
    return connection


def _doctor_snapshot(doctor):
    return (
        doctor.doctors_name or '',
        doctor.prcno or '',
        getattr(doctor, 'email', '') or '',
    )


def _save_link(connection, doctor_id, username, doctor_name='', prcno='', email=''):
    connection.execute(
        '''
        INSERT INTO doctor_account_links (doctor_id, username, doctor_name, prcno, email)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(doctor_id) DO UPDATE SET
            username = excluded.username,
            doctor_name = excluded.doctor_name,
            prcno = excluded.prcno,
            email = excluded.email
        ''',
        (doctor_id, username, doctor_name, prcno, email),
    )


def save_doctor_account_link(doctor, user):
    doctor_name, prcno, email = _doctor_snapshot(doctor)
    connection = _connect()
    try:
        _save_link(
            connection, doctor.pk_emddoctors, user.username,
            doctor_name, prcno, email,
        )
        connection.commit()
    finally:
        connection.close()


def remove_account_doctor_links(username):
    connection = _connect()
    try:
        connection.execute(
            'DELETE FROM doctor_account_links WHERE username = ?', (username,),
        )
        connection.commit()
    finally:
        connection.close()


def read_saved_doctor_links():
    connection = _connect()
    try:
        rows = connection.execute(
            'SELECT doctor_id, username, doctor_name, prcno, email FROM doctor_account_links'
        ).fetchall()
        return [
            {
                'doctor_id': row[0],
                'username': row[1],
                'doctor_name': row[2],
                'prcno': row[3],
                'email': row[4],
            }
            for row in rows
        ]
    finally:
        connection.close()


def _normalize(value):
    return ''.join(character.casefold() for character in (value or '') if character.isalnum())


def _replacement_doctor(link, doctors):
    for field in ('prcno', 'email', 'doctor_name'):
        saved_value = _normalize(link[field])
        if not saved_value:
            continue
        matches = [
            doctor for doctor in doctors
            if _normalize(getattr(doctor, 'doctors_name' if field == 'doctor_name' else field, '')) == saved_value
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def get_doctor_username_map(doctor_records=None):
    doctors = list(doctor_records if doctor_records is not None else EmdDoctor.objects.all())
    doctors_by_id = {doctor.pk_emddoctors: doctor for doctor in doctors}
    connection = _connect()
    try:
        imported = connection.execute(
            "SELECT value FROM doctor_account_link_state WHERE name = 'legacy_import_complete'"
        ).fetchone()
        if not imported:
            legacy_ids = {doctor.doctorsid for doctor in doctors if doctor.doctorsid}
            usernames_by_id = dict(
                User.objects.filter(pk__in=legacy_ids).values_list('pk', 'username')
            )
            for doctor in doctors:
                username = usernames_by_id.get(doctor.doctorsid)
                if username:
                    doctor_name, prcno, email = _doctor_snapshot(doctor)
                    connection.execute(
                        '''
                        INSERT OR IGNORE INTO doctor_account_links
                            (doctor_id, username, doctor_name, prcno, email)
                        VALUES (?, ?, ?, ?, ?)
                        ''',
                        (doctor.pk_emddoctors, username, doctor_name, prcno, email),
                    )
            connection.execute(
                "INSERT INTO doctor_account_link_state (name, value) VALUES ('legacy_import_complete', '1')"
            )
            connection.commit()

        saved_links = connection.execute(
            'SELECT doctor_id, username, doctor_name, prcno, email FROM doctor_account_links'
        ).fetchall()
        resolved = {}
        replacements = []
        for doctor_id, username, doctor_name, prcno, email in saved_links:
            doctor = doctors_by_id.get(doctor_id)
            if doctor is None:
                doctor = _replacement_doctor({
                    'doctor_name': doctor_name,
                    'prcno': prcno,
                    'email': email,
                }, doctors)
                if doctor is None or doctor.pk_emddoctors in resolved:
                    continue
                replacements.append((doctor_id, doctor, username))
            if doctor.pk_emddoctors not in resolved:
                resolved[doctor.pk_emddoctors] = username

        for old_doctor_id, doctor, username in replacements:
            doctor_name, current_prcno, current_email = _doctor_snapshot(doctor)
            connection.execute(
                'DELETE FROM doctor_account_links WHERE doctor_id = ?', (old_doctor_id,),
            )
            _save_link(
                connection, doctor.pk_emddoctors, username,
                doctor_name, current_prcno, current_email,
            )
        for doctor_id, username in resolved.items():
            doctor_name, current_prcno, current_email = _doctor_snapshot(doctors_by_id[doctor_id])
            _save_link(
                connection, doctor_id, username,
                doctor_name, current_prcno, current_email,
            )
        connection.commit()
        return resolved
    finally:
        connection.close()


def get_linked_doctors_for_user(user):
    saved_ids = [
        link['doctor_id']
        for link in read_saved_doctor_links()
        if link['username'] == user.username
    ]
    if saved_ids:
        doctors = list(EmdDoctor.objects.filter(pk_emddoctors__in=saved_ids))
        if len(doctors) == len(saved_ids):
            return doctors

    doctors = list(EmdDoctor.objects.all())
    usernames = get_doctor_username_map(doctors)
    return [
        doctor for doctor in doctors
        if usernames.get(doctor.pk_emddoctors) == user.username
    ]


def get_linked_username_for_doctor(doctor):
    return get_doctor_username_map().get(doctor.pk_emddoctors)


def get_linked_user_for_doctor(doctor):
    username = get_linked_username_for_doctor(doctor)
    if not username:
        return None
    return User.objects.filter(username=username).first()