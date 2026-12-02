import os

KATALOG_PROJEKTU = "."
PLIK_WYJSCIOWY = "pelny_kod_projektu.md"

DOZWOLONE_ROZSZERZENIA = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".sql": "sql",
    ".md": "markdown",
    ".sh": "bash",
}

IGNOROWANE_FOLDERY = {
    "venv",
    "node_modules",
    ".git",
    "__pycache__",
    "dist",
    "build",
    "migrations",
    "media",
    "static",
    "wyjscie_dok",
}

os.makedirs("wyjscie_dok", exist_ok=True)
sciezka_wyjscia = os.path.join("wyjscie_dok", PLIK_WYJSCIOWY)

with open(sciezka_wyjscia, "w", encoding="utf-8") as outfile:
    outfile.write("# PEŁNA DOKUMENTACJA KODU ŹRÓDŁOWEGO - PROJEKT INŻYNIERSKI\n\n")

    for root, dirs, files in os.walk(KATALOG_PROJEKTU):
        dirs[:] = [d for d in dirs if d not in IGNOROWANE_FOLDERY]

        for file in files:
            ext = os.path.splitext(file)[1].lower()
            if ext in DOZWOLONE_ROZSZERZENIA:
                pelna_sciezka = os.path.join(root, file)
                wzgledna_sciezka = os.path.relpath(pelna_sciezka, KATALOG_PROJEKTU)
                
                # Pobieramy odpowiedni tag języka dla Markdowna
                lang_tag = DOZWOLONE_ROZSZERZENIA[ext]

                print(f"Dodaję do bazy kodu: {wzgledna_sciezka}")
                outfile.write(f"\n\n--- PLIK: `{wzgledna_sciezka}` ---\n\n")
                outfile.write(f"```{lang_tag}\n")

                try:
                    with open(pelna_sciezka, "r", encoding="utf-8", errors="ignore") as infile:
                        outfile.write(infile.read())
                except Exception as e:
                    outfile.write(f"# Błąd odczytu pliku: {e}\n")

                outfile.write("\n```\n")

print(f"\nGotowe! Plik znajduje się w: {sciezka_wyjscia}")