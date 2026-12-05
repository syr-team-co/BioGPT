"""Repository-layer modules."""

__all__ = ["chat_repository", "user_path_repository"]


def __getattr__(name):
    if name == "chat_repository":
        from backend.repositories.chat_repository import chat_repository

        return chat_repository
    if name == "user_path_repository":
        from backend.repositories.user_path_repository import user_path_repository

        return user_path_repository
    raise AttributeError(name)
