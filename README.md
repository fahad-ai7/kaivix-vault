# Kaivix Vault

A personal file catalogue for Windows. Track folders, keep the latest saved copy of their files and find an item by its current or previous name. Your catalogue and copies stay on your computer.

Built with **Python**, **PySide6 (Qt)** for the desktop interface, and **SQLite** for the local catalogue. PDF and DOCX excerpts are processed in a separate, time-limited process. Both themes are shown below.

![Vault in light mode](docs/light.png)
![Vault in dark mode](docs/dark.png)

## Start on Windows

1. Extract the entire ZIP. Open the extracted Kaivix-Vault folder.
2. Double-click **Start Vault.cmd**. The first launch uses your Python installation to create a private environment and download the app's dependencies. Use Python 3.11 or newer; Python 3.12 works with the launcher.
3. Click **Add files…** to pick PDFs, Word documents, spreadsheets, presentations, or text files. Hold Ctrl to pick several. Use **All files** for other formats. You can also choose **Add folder** to track an entire folder. When the status bar shows **Last synced**, choose an item to see its history.

To run manually, install the packages in requirements.txt using your preferred Python environment and run `python app.py`.

## Use your library

- Click a folder name in the main table to open its original location in Explorer. Click a tracked folder in the sidebar to filter its contents. Select a file and use **Open original** or **Copy original path**.
- Search by name or former path. **PDFs** and **Documents** narrow the list without moving files. Time searches like “PDFs last week” use dates when Vault observed activity. A first scan records **First seen**, regardless of when the file was originally created.
- Vault checks every 30 seconds while it is open. **Sync now** checks immediately. Select a tracked folder to pause or resume tracking. Unreadable folders and offline drives can be retried later. Changes between scans may be missed.
- A move or rename within one tracked root can be linked when the filesystem supplies a unique file ID. Moving between separately tracked roots, drives, or through cloud-only placeholders can limit that association. Symbolic links and Windows reparse points are skipped.
- **Restore saved copy** writes the saved file or folder tree into a destination you pick. Vault refuses to overwrite an existing destination. A folder restore includes retained missing items as well as available items. If two retained files have the same relative path, Vault gives the second file a distinct name.
- Select an item and click **Delete from Vault…** in Details to permanently remove its entry, history and saved copy. Review the path and confirm. Deleting a tracked location also stops tracking it. A deleted path inside a tracked folder is excluded from future scans until explicitly added again. The original stays on disk.
- Use **Appearance** at the bottom left to switch between blue-and-white and dark mode.

## Storage

Vault keeps the latest successfully copied contents for each item and a separate history of observed path and modification events. Editing a file replaces its prior saved contents after the new copy succeeds. Losing the original does not remove the saved copy. A copied folder includes all regular file types and empty subfolders. Identical contents share storage. Files are checked against their saved hash during restoration.

Vault stores the catalogue and file contents under `%LOCALAPPDATA%\KaivixVault`. Storage use depends on the files you track. Both source and vault may be on the same physical drive, so this setup alone does not recover from drive loss. Pausing tracking keeps saved data. Exit the app before moving or backing up its storage directory.

## Ask about a document

Select a saved file and click **Read / ask about document**. View the local text excerpt, then optionally click **Ask about this document**. Choose OpenAI or Claude, enter your provider API key, load the models available to your account (or type a model ID), and choose a text model. Review or edit the excerpt and enter a question. **Send question and visible text** sends those two fields to the selected provider. Responses are displayed inside Vault. The provider may charge your API account. The app holds credentials in memory for the current session.

PDF preview reads text from up to the first five pages. DOCX and common text formats support local text excerpts of up to 12,000 characters. Scanned PDFs may need OCR elsewhere. Other file types can still be saved, opened and restored.

## Development checks

From the extracted project directory, run `python -m unittest discover -s tests -v`. The recovery tests use isolated temporary folders.

Individual files are tracked by their original paths. For rename and move tracking within a folder, choose **Add folder**.
