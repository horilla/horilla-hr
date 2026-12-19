from django.urls import path

from base.registration import views

urlpatterns = [
    path(
        "registration/",
        views.registration_page_view,
        name="registration-page",
    ),
    path(
        "registration/delete/",
        views.registration_delete_view,
        name="registration-delete",
    ),
    path(
        "support/",
        views.support_page_view,
        name="support-page",
    ),
    path("support/chat/", views.chat_panel_view, name="chat-panel"),
    path("support/chat/messages/", views.chat_messages_view, name="chat-messages"),
    path("support/chat/send/", views.chat_send_view, name="chat-send"),
    path(
        "registration/wizard/",
        views.registration_wizard_view,
        name="registration-wizard",
    ),
]
