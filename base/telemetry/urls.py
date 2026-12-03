from django.urls import path

from base.telemetry import views

urlpatterns = [
    path(
        "settings/privacy-product-insights/",
        views.telemetry_settings_view,
        name="telemetry-settings",
    ),
    path(
        "settings/privacy-product-insights/preview/",
        views.telemetry_preview_view,
        name="telemetry-preview",
    ),
    path(
        "settings/privacy-product-insights/send/",
        views.telemetry_send_view,
        name="telemetry-send",
    ),
    path(
        "settings/privacy-product-insights/regenerate/",
        views.telemetry_regenerate_view,
        name="telemetry-regenerate",
    ),
    path(
        "settings/privacy-product-insights/delete/",
        views.telemetry_delete_view,
        name="telemetry-delete",
    ),
    path(
        "settings/privacy-product-insights/prompt/",
        views.telemetry_prompt_view,
        name="telemetry-prompt",
    ),
    path(
        "settings/privacy-product-insights/dismiss-advisory/",
        views.telemetry_dismiss_advisory_view,
        name="telemetry-dismiss-advisory",
    ),
    path(
        "settings/privacy-product-insights/docs/",
        views.telemetry_docs_view,
        name="telemetry-docs",
    ),
]
