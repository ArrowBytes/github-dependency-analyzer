"""Parser for requirements.txt (M1: plain requirement lines only; full pip syntax arrives in M4)."""

import re

from packaging.requirements import InvalidRequirement, Requirement

from analyzer.models import Evidence, Issue, Project

# A '#' starts a comment at the start of a line or after whitespace (pip's rule),
# so '#' inside a URL such as 'git+https://...#egg=x' is kept.
COMMENT_PATTERN = re.compile(r"(^|\s)#.*$")


def parse(path: str, text: str, project: Project) -> tuple[list[Evidence], list[Issue]]:
    """Read requirements.txt text; return one Evidence per requirement and an Issue per bad line."""
    evidence: list[Evidence] = []
    issues: list[Issue] = []
    for line_number, line_text in enumerate(text.splitlines(), start=1):
        content = strip_comment(line_text)
        if not content:
            continue
        if content.startswith("-"):
            issues.append(unsupported_option_issue(path, line_number, content))
            continue
        try:
            requirement = Requirement(content)
        except InvalidRequirement as error:
            issues.append(malformed_line_issue(path, line_number, content, error))
            continue
        evidence.append(
            Evidence(
                kind="declared",
                raw_name=requirement.name,
                version_spec=str(requirement.specifier),
                file_path=path,
                line=line_number,
                line_text=line_text.strip(),
                project_id=project.id,
                scope="runtime",
            )
        )
    return evidence, issues


def strip_comment(line: str) -> str:
    """Remove a trailing '# comment' and surrounding spaces."""
    return COMMENT_PATTERN.sub("", line).strip()


def unsupported_option_issue(path: str, line_number: int, content: str) -> Issue:
    """Issue for pip option lines like '-r other.txt' or '-e .', which are not handled yet."""
    option = content.split()[0]
    return Issue(
        code="UNSUPPORTED_LINE",
        severity="info",
        file=path,
        message=f"Line {line_number}: pip option '{option}' is not handled yet, so it was skipped.",
        hint="Support for pip options such as -r and -e is planned.",
    )


def malformed_line_issue(path: str, line_number: int, content: str, error: Exception) -> Issue:
    """Issue for a line that is not a valid requirement."""
    return Issue(
        code="MALFORMED_LINE",
        severity="warning",
        file=path,
        message=f"Line {line_number}: could not read '{content}' ({error}).",
        hint="Each line should look like 'package', 'package==1.2' or 'package>=1.0,<2'.",
    )
