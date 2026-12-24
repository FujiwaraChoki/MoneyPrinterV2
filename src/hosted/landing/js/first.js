// Links like /#/password/... are from before this page was here. They belong to the app.
if (location.hash.startsWith("#/")) location.replace(`app${location.hash}`);
document.documentElement.classList.add("js");
