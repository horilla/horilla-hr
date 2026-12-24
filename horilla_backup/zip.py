import os
import zipfile

# Uploaded Google Drive credentials: today's folder and the one of earlier versions.
KEY_FOLDERS = ("gdrive_oauth_credentials_file", "gdrive_service_account_file")


def zip_folder(folder_path, output_zip_path):
    """
    Zip a folder for a backup that leaves this server.

    Hidden files stay out: the container keeps its generated SECRET_KEY in one
    (horilla/startup_secrets.py). No upload has a name starting with a dot.
    """
    with zipfile.ZipFile(output_zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
        # Walk the directory
        for root, dirs, files in os.walk(folder_path):
            dirs[:] = [
                name
                for name in dirs
                if not name.startswith(".") and name not in KEY_FOLDERS
            ]
            for file in files:
                if file.startswith("."):
                    continue
                # Create the full filepath
                file_path = os.path.join(root, file)
                # Add file to zip, preserving the folder structure
                zipf.write(file_path, os.path.relpath(file_path, folder_path))
