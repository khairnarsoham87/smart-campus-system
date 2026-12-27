"""
tools/new_password.py - the administrator forgot the password. Started by NEW_PASSWORD.bat: a small window asks for a new one.
It works only on the computer with the folder of the project: who can open this folder can change everything in it anyway.
The password is saved only as a hash, like on the website. All other browsers are signed out, and Activity shows that it happened.
"""
import os
import sys
import tkinter as tk

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from werkzeug.security import generate_password_hash

import accounts
import activity
import database

INK, SOFT, RED, GREEN, PETROL = "#12212B", "#51606E", "#C3283F", "#1B7F4B", "#0F5C6E"


def admins():
    db = database.connect()
    try:
        return [(r["id"], r["email"], r["name"]) for r in db.execute("SELECT id, email, name FROM users WHERE role = 'admin' AND active = 1 ORDER BY id")]
    finally:
        db.close()


def problem(new, again):
    if len(new) < accounts.MIN_PASSWORD:
        return f"Use at least {accounts.MIN_PASSWORD} characters."
    if new in [user[2] for user in database.FIRST_USERS]:
        return "This is the first password from the guide, everybody knows it. Choose another one."
    if new != again:
        return "The two passwords are different. Type them again."
    return ""


def save(user_id, new):
    db = database.connect()
    try:
        name = db.execute("SELECT name FROM users WHERE id = ? AND role = 'admin' AND active = 1", (user_id,)).fetchone()["name"]
        db.execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(new), user_id))
        activity.add(db, name, "Sign-in", "New password set on the computer itself, with NEW_PASSWORD.bat.", warn=True)
        db.commit()
    finally:
        db.close()


class Window(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Smart Campus - new password")
        self.configure(bg="white", padx=28, pady=22)
        self.resizable(False, False)
        try:
            self.iconbitmap(os.path.join(HERE, "static", "app.ico"))
        except tk.TclError:
            pass
        self.people = admins() if os.path.exists(database.DB_PATH) else []
        self.text("New password for the administrator", 14, INK, "bold")
        if not self.people:
            self.text("No administrator was found. Start Smart Campus once with START.bat, then try again.", 10, RED)
            return
        self.text("Email for the sign-in", 10, SOFT, top=14)
        self.who = tk.StringVar(value=self.people[0][1])
        if len(self.people) == 1:
            self.text(self.people[0][1], 12, INK, "bold")
        else:
            tk.OptionMenu(self, self.who, *[p[1] for p in self.people]).pack(anchor="w")
        self.new = self.field(f"New password, at least {accounts.MIN_PASSWORD} characters")
        self.again = self.field("The same password again")
        self.show = tk.BooleanVar()
        tk.Checkbutton(self, text="Show the password", variable=self.show, command=self.look, bg="white", fg=INK, activebackground="white", font=("Segoe UI", 10)).pack(anchor="w", pady=(8, 0))
        self.result = self.text("", 10, RED, top=8)
        self.button = tk.Button(self, text="Save the new password", command=self.press, bg=PETROL, fg="white", activebackground=INK, activeforeground="white",
                                relief="flat", font=("Segoe UI", 11, "bold"), padx=16, pady=8, cursor="hand2")
        self.button.pack(anchor="w", pady=(10, 0))
        self.bind("<Return>", lambda event: self.press())
        self.new.focus_set()

    def text(self, words, size, colour, weight="normal", top=0):
        label = tk.Label(self, text=words, bg="white", fg=colour, font=("Segoe UI", size, weight), wraplength=380, justify="left")
        label.pack(anchor="w", pady=(top, 0))
        return label

    def field(self, words):
        self.text(words, 10, SOFT, top=12)
        entry = tk.Entry(self, show="\u2022", width=34, font=("Segoe UI", 13), relief="solid", bd=1)
        entry.pack(anchor="w", ipady=5)
        return entry

    def look(self):
        for entry in (self.new, self.again):
            entry.configure(show="" if self.show.get() else "\u2022")

    def press(self):
        if str(self.button["state"]) == "disabled":
            return
        wrong = problem(self.new.get(), self.again.get())
        if not wrong:
            try:
                save(next(p[0] for p in self.people if p[1] == self.who.get()), self.new.get())
            except Exception as error:
                wrong = f"It was not saved ({type(error).__name__}). Close this window and try again."
        self.result.configure(text=wrong or "Saved. Sign in with this email and the new password. Write it on paper. You can close this window.", fg=RED if wrong else GREEN)
        if not wrong:
            self.new.delete(0, "end")
            self.again.delete(0, "end")
            self.button.configure(state="disabled")


if __name__ == "__main__":
    window = Window()
    window.update_idletasks()
    window.geometry(f"+{(window.winfo_screenwidth() - window.winfo_reqwidth()) // 2}+{(window.winfo_screenheight() - window.winfo_reqheight()) // 3}")
    window.attributes("-topmost", True)
    window.mainloop()
