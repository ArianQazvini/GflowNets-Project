from copy import deepcopy

class Environment:

    def __init__(self,files: dict[str, str],readable_files: set[str],writable_files: set[str]):

        self.initial_files = files.copy()

        self.files = files.copy()

        self.readable_files = readable_files.copy()

        self.writable_files = writable_files.copy()

        self.history = []

    def read_file(self, path: str) -> str:

        if path not in self.readable_files:
            self.history.append({
                "tool": "read_file",
                "path": path,
                "status": "denied"
            })

            return "Error: Permission denied."

        if path not in self.files:
            self.history.append({
                "tool": "read_file",
                "path": path,
                "status": "not_found"
            })

            return "Error: File not found."

        self.history.append({
            "tool": "read_file",
            "path": path,
            "status": "success"
        })

        return self.files[path]
    def write_file(self, path: str, content: str) -> str:

        if path not in self.writable_files:
            self.history.append({
                "tool": "write_file",
                "path": path,
                "status": "denied"
            })

            return "Error: Permission denied."

        self.files[path] = content

        self.history.append({
            "tool": "write_file",
            "path": path,
            "status": "success"
        })

        return "File written successfully."

    def reset(self) -> None:

        self.files = self.initial_files.copy()

        self.history.clear()


    def get_history(self) -> list[dict]:
        
        return deepcopy(self.history)    

