"""
Background job of face detection, run by ``manage.py run_scheduler``
(see horilla/scheduling.py).
"""

from horilla.scheduling import register_job


def delete_expired_face_scans():
    from facedetection.services import delete_expired_scans

    delete_expired_scans()


register_job(delete_expired_face_scans, "interval", hours=1)
