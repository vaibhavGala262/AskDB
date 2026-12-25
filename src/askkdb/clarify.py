"""Questions the agent asks back, and the answers people give."""

from pydantic import BaseModel, Field, field_validator


class Clarification(BaseModel):
    question: str = Field(description="One short question for the user.")
    options: list[str] = Field(
        description="2 to 4 different readings, in plain words the user would understand."
    )

    @field_validator("options")
    @classmethod
    def _is_a_real_choice(cls, options: list[str]) -> list[str]:
        options = [option.strip() for option in options]
        if not 2 <= len(set(options)) == len(options) <= 4 or "" in options:
            raise ValueError("give 2 to 4 different options")
        return options

    def read(self, reply: str) -> str:
        """Accept an option's number or any answer in the user's own words."""
        if reply.isdecimal() and 1 <= int(reply) <= len(self.options):
            return self.options[int(reply) - 1]
        return reply


class Answered(BaseModel):
    question: str
    answer: str
