import os

from config import ROOT_DIR
from termcolor import colored

def print_banner() -> None:
    """
    Prints the introductory ASCII Art Banner.

    Returns:
        None
    """
    with open(os.path.join(ROOT_DIR, "assets", "banner.txt"), "r", encoding="utf-8") as file:
        print(colored(file.read(), "green"))
