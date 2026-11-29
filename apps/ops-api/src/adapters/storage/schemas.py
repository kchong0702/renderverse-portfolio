from pydantic import BaseModel, ConfigDict


class UploadTarget(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    url: str
    """Where the browser PUTs the file"""

    headers: dict[str, str]
    """Headers the PUT must send unchanged"""


__all__ = ["UploadTarget"]
