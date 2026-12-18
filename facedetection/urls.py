from django.urls import path

from .views import *

urlpatterns = [
    path("config/", FaceDetectionConfigAPIView.as_view()),
    path("setup/", EmployeeFaceDetectionGetPostAPIView.as_view()),
    path("status/", FaceStatusAPIView.as_view()),
    path("challenge/", FaceChallengeAPIView.as_view()),
    path("probe/", FaceProbeAPIView.as_view()),
    path("registration/request/", RegistrationRequestAPIView.as_view()),
    path("registration/authorize/", RegistrationAuthorizeAPIView.as_view()),
    path(
        "registration/authorize-challenge/",
        RegistrationAuthorizeChallengeAPIView.as_view(),
    ),
    path("registration/pending/", RegistrationPendingAPIView.as_view()),
    path("registration/<int:pk>/decide/", RegistrationDecideAPIView.as_view()),
    path("registration/<int:pk>/photo/", RegistrationPhotoAPIView.as_view()),
    path("toggle/", enable_disable_face_detection, name="face-detection-toggle"),
    path("", face_detection_config, name="face-config"),
]
