from dataclasses import dataclass, field, asdict
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class CourseOutcome:
    co_id: str  # e.g., "CLO1", "CLO2"
    description: str
    program_outcomes: str = "PGO a"  # Short code e.g. "PGO a"
    graduate_outcome_desc: str = "a) Apply knowledge of mathematics and sciences to solve engineering problems"
    performance_indicator: str = "a.1. Apply concepts in mathematics to solve engineering problems."
    iga_aligned: str = "IGA2"
    target_score_pct: float = 75.0  # Degree (from CO): 75 in Base-50 (equivalent to 50% raw accuracy)
    target_class_pass_pct: float = 50.0  # Target (% of Students achieving CLO): 50%
    ied_level: str = ""
    ied: str = ""

    def __post_init__(self):
        raw_ied = self.ied_level if self.ied_level not in (None, "") else (self.ied or "")
        lvl = str(raw_ied).strip().upper()
        self.ied_level = lvl
        self.ied = lvl


@dataclass
class AssessmentItem:
    item_id: str  # Label e.g., "A1", "Q1", "Q2", "MTE", "A3", "Q3", "Q4", "FTE"
    name: str  # e.g., "Formative Activity 1", "Quiz 1", "Midterm Exam"
    max_score: float = 30.0
    co_id: str = "CLO1"  # Aligned CLO(s), e.g. "CLO1" or "CLO1, CLO2"
    weight_pct: float = 20.0  # Item weight within the term (0 for FA, >0 for SA)
    clo_points: Dict[str, float] = field(default_factory=dict)  # Per-CLO max points, e.g. {"CLO1": 15.0, "CLO2": 15.0}
    date: str = ""

    def __post_init__(self):
        import re
        raw_clos = [
            p.split(":")[0].strip().upper()
            for p in re.split(r"[,;/]+", str(self.co_id or "CLO1"))
            if p.strip()
        ]
        clos = []
        for c in raw_clos:
            if c and c not in clos:
                clos.append(c)
        if not clos:
            clos = ["CLO1"]

        # Parse inline "CLO1:15, CLO2:15" if present in co_id
        inline_pts: Dict[str, float] = {}
        for p in re.split(r"[,;/]+", str(self.co_id or "")):
            if ":" in p:
                k, v = p.split(":", 1)
                k_clean = k.strip().upper()
                try:
                    inline_pts[k_clean] = float(v.strip())
                except ValueError:
                    pass

        cleaned_pts: Dict[str, float] = {}
        if isinstance(self.clo_points, dict):
            for k, v in self.clo_points.items():
                try:
                    val = float(v)
                    if val > 0:
                        cleaned_pts[str(k).strip().upper()] = val
                except (ValueError, TypeError):
                    pass

        for k, v in inline_pts.items():
            if k not in cleaned_pts and v > 0:
                cleaned_pts[k] = v

        total = float(self.max_score or 30.0)
        n_clos = max(1, len(clos))
        default_each = round(total / n_clos, 2)

        final_pts: Dict[str, float] = {}
        for c in clos:
            final_pts[c] = cleaned_pts.get(c, default_each)

        self.clo_points = final_pts
        self.co_id = ", ".join(clos)
        pts_sum = round(sum(final_pts.values()), 2)
        if pts_sum > 0:
            self.max_score = pts_sum


@dataclass
class AssessmentCategory:
    category_id: str  # e.g., "MID_FA1", "MID_SA1", "MID_SA2"
    term: str  # "Midterm" or "Finals"
    assessment_type: str = "SA"  # "FA" (Formative) or "SA" (Summative)
    assessment_code: str = "SA1"  # "FA1", "FA2", "SA1", "SA2", "SA3"
    name: str = "Summative Assessment 1 (Quizzes)"
    lec_lab: str = "Lecture"
    weight_pct: float = 40.0  # Weight of this category within the term (0 for FA, e.g. 40% for SA1, 60% for SA2)
    items: List[AssessmentItem] = field(default_factory=list)


@dataclass
class TermConfig:
    term_name: str  # "Midterm", "Finals"
    weight_pct: float = 50.0


@dataclass
class StudentRecord:
    student_id: str
    last_name: str
    first_name: str
    middle_initial: str = ""
    program_year: str = "BSEE 2A"
    scores: Dict[str, float] = field(default_factory=dict)  # item_id -> raw score
    grade_status: str = ""
    remarks: str = ""
    clo_scores: Dict[str, float] = field(default_factory=dict)

    @property
    def full_name(self) -> str:
        if self.first_name:
            mi = f" {self.middle_initial}" if self.middle_initial else ""
            return f"{self.last_name}, {self.first_name}{mi}".strip()
        return self.last_name


@dataclass
class CQIIndicator:
    category: str = ""
    number: int = 1
    title: str = ""
    subtitle: str = ""
    mark: str = "✓"  # "✓" or "✗"
    remarks: str = ""


@dataclass
class CQIPlan:
    date_of_evaluation: str = "October 2026"
    indicators: List[CQIIndicator] = field(default_factory=list)
    key_strengths: str = (
        "Course delivery strictly followed the OBE syllabus learning plan, utilizing problem-based learning, "
        "collaborative group activities (FA1), and structured rubric-based summative assessments (SA1 & SA2)."
    )
    areas_for_improvement: str = (
        "Some students encountered difficulties in setting up multi-loop nodal/mesh differential equations "
        "and time-domain RLC transient analysis under time constraints during major examinations."
    )
    action_plan: str = (
        "1. Increase guided problem-solving drills and simulation verification during formative group activities (FA1).\n"
        "2. Conduct targeted remedial review sessions prior to term examinations focusing on CLOs with <75% average score.\n"
        "3. Provide step-by-step rubric exemplars for multi-source network theorem and transient problems."
    )


def get_default_prereq_coreq_table() -> List[Dict[str, str]]:
    return []


def get_default_sdg_table() -> List[Dict[str, str]]:
    return []


def get_default_syllabus_assessment_activities() -> List[Dict[str, str]]:
    return [
        {
            "type": "Formative",
            "code": "FA1",
            "activity": "Oral Recitation",
            "description": (
                "Oral recitations require students to explain, articulate, and analyze fundamental engineering concepts, "
                "laws, and operational principles. Emphasis is placed on demonstrating conceptual understanding, applying "
                "principles to practical engineering problems, and communicating technical reasoning clearly and logically."
            ),
            "clo_aligned": "CLO1",
            "rubric_ref": "FA1: Oral Recitation Rubric",
        },
        {
            "type": "Formative",
            "code": "FA2",
            "activity": "Group Activity",
            "description": (
                "Collaborative team-based exercises and simulation activities where students solve, analyze, and troubleshoot "
                "practical engineering systems and networks. Reinforces foundational problem-solving, collaborative teamwork, "
                "and technical documentation."
            ),
            "clo_aligned": "CLO2",
            "rubric_ref": "FA2: Group Activity Rubric",
        },
        {
            "type": "Summative",
            "code": "SA1",
            "activity": "Quizzes",
            "description": (
                "Periodic summative assessments comprising conceptual questions, short essays, and structured mathematical "
                "problem-solving scenarios. Designed to incrementally evaluate the students' analytical grasp of core principles "
                "prior to major examinations."
            ),
            "clo_aligned": "CLO1, CLO2",
            "rubric_ref": "SA1/SA2: Problem Solving Rubric",
        },
        {
            "type": "Summative",
            "code": "SA2",
            "activity": "Term Examination",
            "description": (
                "Comprehensive summative examinations evaluating students' overall mastery of course outcomes through a rigorous "
                "mix of conceptual analysis, multi-step problem solving, and analytical design scenarios."
            ),
            "clo_aligned": "CLO1, CLO2",
            "rubric_ref": "SA1/SA2: Problem Solving Rubric",
        },
    ]


def get_default_learning_plan_table() -> List[Dict[str, Any]]:
    return [
        {
            "ilo": (
                "• Recognize the university VMGO & Institutional Graduate Attributes.\n"
                "• Appreciates the significance of PEOs and PGOs of the programs.\n"
                "• Recognize the rules and regulations of the course and the grading system."
            ),
            "clo": "",
            "time_frame": "1 hour",
            "topics": (
                "• Course Orientation\n"
                "• VMGO & IGA of the University\n"
                "• PEOs & PGOs of the program.\n"
                "• Rules and regulations of the course & grading system\n"
                "• Presentation of the course outline"
            ),
            "tla": "• On-site or online meeting",
            "required_reading": "• USeP Student Handbook (2016 edition)",
            "assessment_activities": "• N/A",
            "merge_assessment_with_prev": False,
        }
    ]




def get_sample_ee211_learning_plan_table() -> List[Dict[str, Any]]:
    """Returns the full 10-row EE 211 sample learning plan with merged assessment activities."""
    return [
        {
            "ilo": (
                "• Recognize the university VMGO & Institutional Graduate Attributes.\n"
                "• Appreciates the significance of PEOs and PGOs of the programs.\n"
                "• Recognize the rules and regulations of the course and the grading system."
            ),
            "clo": "",
            "time_frame": "1 hour",
            "topics": (
                "• Course Orientation\n"
                "• VMGO & IGA of the University\n"
                "• PEOs & PGOs of the program.\n"
                "• Rules and regulations of the course & grading system\n"
                "• Presentation of the course outline"
            ),
            "tla": "• On-site or online meeting",
            "required_reading": "• USeP Student Handbook (2016 edition)",
            "assessment_activities": "• N/A",
            "merge_assessment_with_prev": False,
        },
        {
            "ilo": (
                "• Formulate basic circuit equations using voltage and current laws to solve unknown variables "
                "in fundamental networks. (CDIO Skills: 1.2.1, 2.1.1)"
            ),
            "clo": "CLO1",
            "time_frame": "4 hours",
            "topics": "• DC/AC SOURCES AND ELECTRICAL CIRCUIT COMPONENTS, VOLTAGE AND CURRENT LAWS",
            "tla": (
                "• Student-based Learning\n• Flipped Classroom\n• Collaborative and Team Learning\n"
                "• Active Learning\n• Technology Integration\n• Problem sets\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": False,
        },
        {
            "ilo": (
                "• Set up and solve linear equations using general nodal and mesh analysis methods for complex "
                "circuit networks. (CDIO Skills: 1.2.1, 2.1.2)"
            ),
            "clo": "CLO1",
            "time_frame": "7 hours",
            "topics": "• NODAL AND MESH ANALYSIS\n  o General mesh analysis\n  o General nodal analysis",
            "tla": (
                "• Student-based Learning\n• Flipped Classroom\n• Collaborative and Team Learning\n"
                "• Active Learning\n• Technology Integration\n• Problem sets\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": True,
        },
        {
            "ilo": (
                "• Simplify multi-source electrical networks into equivalent circuits using standard theorems. "
                "(CDIO Skills: 1.2.1, 2.1.3, 2.1.4)"
            ),
            "clo": "CLO2",
            "time_frame": "12 hours",
            "topics": (
                "• CIRCUIT ANALYSIS TECHNIQUES\n"
                "  o Linearity and superposition\n"
                "  o Source transformation\n"
                "  o Thevenin and Norton equivalent circuits\n"
                "  o Maximum power transfer\n"
                "  o Delta-Wye conversion\n"
                "  o Circuits with controlled sources and the ideal op amp"
            ),
            "tla": (
                "• Student-based Learning\n• Flipped Classroom\n• Collaborative and Team Learning\n"
                "• Active Learning\n• Technology Integration\n• Problem sets\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": True,
        },
        {
            "ilo": (
                "• Demonstrate midterm competence on covered course outcomes."
            ),
            "clo": "CLO1",
            "time_frame": "3 hours",
            "topics": "MIDTERM EXAMINATION",
            "tla": "• Conduct of Midterm Examination – Independent Assessment",
            "required_reading": "",
            "assessment_activities": "• SA2 – Term Examination",
            "merge_assessment_with_prev": False,
        },
        {
            "ilo": (
                "• Explain the characteristics of energy-storing elements and calculate their voltage-current "
                "relationship. (CDIO Skills: 1.2.1, 2.1.1)"
            ),
            "clo": "CLO1",
            "time_frame": "4 hours",
            "topics": "• CHARACTERISTICS OF ENERGY-STORING ELEMENTS\n  o Capacitors and capacitance\n  o Inductors and inductance",
            "tla": (
                "• Student-based Learning\n• Flipped Classroom\n• Collaborative and Team Learning\n"
                "• Active Learning\n• Technology Integration\n• Problem Sets\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": False,
        },
        {
            "ilo": (
                "• Determine the transient and steady-state responses of source-free and driven first-order "
                "circuits. (CDIO Skills: 1.2.1, 2.1.2, 2.1.3)"
            ),
            "clo": "CLO1\nCLO2",
            "time_frame": "8 hours",
            "topics": "• ANALYSIS OF RL AND RC CIRCUITS\n  o Source-free RL and RC circuits\n  o Driven RL and RC circuits",
            "tla": (
                "• Student-based Learning\n• Flipped Classroom\n• Collaborative and Team Learning\n"
                "• Active Learning\n• Technology Integration\n• Problem Sets\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": True,
        },
        {
            "ilo": (
                "• Calculate the complete response of series and parallel second-order circuits. "
                "(CDIO Skills: 1.2.1, 2.1.2, 2.1.5)"
            ),
            "clo": "CLO1\nCLO2",
            "time_frame": "6 hours",
            "topics": (
                "• ANALYSIS OF RLC CIRCUITS\n"
                "  o Source-free series and parallel RLC circuits\n"
                "  o Complete response of RLC circuits"
            ),
            "tla": (
                "• Student-based Learning\n• Flipped Classroom\n• Collaborative and Team Learning\n"
                "• Active Learning\n• Technology Integration\n• Learning Journals\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": True,
        },
        {
            "ilo": (
                "• Apply phasor concepts and impedance parameters to perform nodal and mesh analysis in the "
                "frequency domain. (CDIO Skills: 1.2.1, 2.1.2, 2.1.4)"
            ),
            "clo": "CLO1\nCLO2",
            "time_frame": "6 hours",
            "topics": (
                "• SINUSOIDAL STEADY-STATE ANALYSIS IN THE FREQUENCY DOMAIN\n"
                "  o The phasor concept and phasor diagram\n"
                "  o Concept of impedance and admittance\n"
                "  o Nodal and mesh analysis"
            ),
            "tla": (
                "• Collaborative and Team Learning\n• Active Learning\n• Technology Integration\n"
                "• Learning Journals\n• Lecture"
            ),
            "required_reading": "• Ref01-08",
            "assessment_activities": "• FA1 – Group Activity\n• SA1 – Quiz",
            "merge_assessment_with_prev": True,
        },
        {
            "ilo": (
                "• Demonstrate mastery of time-varying circuits, transient analysis, and frequency-domain "
                "steady-state analysis."
            ),
            "clo": "CLO1\nCLO2",
            "time_frame": "3 hours",
            "topics": "FINAL EXAMINATION",
            "tla": "• Conduct of Final Examination – Independent Assessment",
            "required_reading": "",
            "assessment_activities": "• SA2 – Term Examination",
            "merge_assessment_with_prev": False,
        },
    ]


def get_default_references_table() -> List[Dict[str, str]]:
    """Clean slate: newly created subjects start with an empty references list."""
    return []


def get_default_policies_table() -> List[Dict[str, str]]:
    return [
        {
            "number": "1",
            "title": "Attendance and Punctuality",
            "description": (
                "Classroom attendance is an integral part of the educational experience; therefore, it is the student's "
                "responsibility to attend class. Attendance will be checked at every meeting. A student who accumulates "
                "exceeding 20% of the prescribed number of class hours will automatically be dropped from the course "
                "(unexcused absences). Arriving 15 minutes after the scheduled start time constitutes a late mark. "
                "Three late marks equate to one unexcused absence."
            ),
        },
        {
            "number": "2",
            "title": "Behavior and Decorum",
            "description": (
                "Respectful, inclusive, and professional behavior is always expected. The use of polite and non-discriminatory "
                "language is strictly observed in line with the University's commitment to a gender-fair and inclusive learning "
                "environment, and adherence to RA 11313, also known as the Safe Spaces Act."
            ),
        },
        {
            "number": "3",
            "title": "Gadget Use",
            "description": (
                "Mobile phones, tablets, and laptops must be stowed away during standard lectures to minimize distractions. "
                "However, laptops are expressively permitted and encouraged during designated practical sessions, such as when "
                "developing scripts for laboratory data automation or running circuit simulations."
            ),
        },
        {
            "number": "4",
            "title": "Dress Code",
            "description": "Wearing the prescribed university uniform is a must in accordance with the Student Handbook.",
        },
        {
            "number": "5",
            "title": "Submission of Coursework",
            "description": (
                "Extensions and late submissions of requirements will only be considered if done in writing to the lecturer "
                "at least two days before the due date. Generally, no extension will be given for the assignments.\n"
                "• Should work be submitted after the due date without written approval for an extension, a penalty of 5% "
                "deduction from the grade will be incurred for every 2 days it is late.\n"
                "• Should the work be assessed as being close to a PASS grade, but the standard has not yet been fully met, "
                "the lecturer may offer the opportunity to resubmit."
            ),
        },
        {
            "number": "6",
            "title": "Use of AI Tools",
            "description": (
                "The responsible use of generative AI tools (e.g., ChatGPT, Grammarly, Quillbot) is permitted only when "
                "explicitly allowed by the instructor for specific tasks. All AI-assisted work must be properly cited or declared."
            ),
        },
        {
            "number": "7",
            "title": "Academic Honesty",
            "description": (
                "All USePians are bound to follow the rules and regulations stipulated in the student handbook of the University "
                "and the College. Academic dishonesty includes cheating in any form, plagiarism, and similar offenses.\n"
                "• Cheating on any assignment or examination incurs a minimum penalty of zero for that work and referral to OSAS.\n"
                "• Submitting AI-generated content as original work without disclosure is considered academic dishonesty (max 15% similarity threshold)."
            ),
        },
        {
            "number": "8",
            "title": "Inclusivity and Reasonable Accommodation",
            "description": (
                "The University promotes an inclusive learning environment and equitable access to learning opportunities. "
                "Learners who may require reasonable accommodation are encouraged to avail of the University's established "
                "mechanism under the Procedures Manual on Provision of Reasonable Accommodation for Learners with Special "
                "Needs (PM-USeP-PRA). Duly endorsed instructional and assessment-related accommodations shall be implemented "
                "in accordance with University procedures while maintaining the essential learning outcomes and academic requirements of the course."
            ),
        },
        {
            "number": "9",
            "title": "Conduct of Quizzes and Examinations",
            "description": (
                "• Keep calculator jackets, smartphones, and irrelevant items inside bags.\n"
                "• Do not round off intermediate values to avoid accumulated rounding errors; final answers must be in three decimal places.\n"
                "• Write legibly using black or blue ballpoint pen and show all pertinent solutions clearly.\n"
                "• Math plate is used during quizzes and bluebook for term examinations.\n"
                "• No special quizzes or examinations will be given except for valid, documented reasons."
            ),
        },
        {
            "number": "10",
            "title": "Use of Calculators",
            "description": (
                "Allowed calculators must follow the Professional Regulatory Commission (PRC) recommendations "
                "(https://www.prc.gov.ph/node/6984) for non-programmable calculators."
            ),
        },
        {
            "number": "11",
            "title": "Group Work and Independent Effort",
            "description": (
                "Every group must ensure equitable contributions from all members. Directly sharing completed circuits, "
                "code, or written reports across groups is considered plagiarism and will result in a zero (0) for all involved parties."
            ),
        },
        {
            "number": "12",
            "title": "Cleanliness and Energy Conservation",
            "description": (
                "Observe cleanliness before and after class. Ensure all plugged devices and lights are turned off before leaving the classroom."
            ),
        },
        {
            "number": "13",
            "title": "Communication Channels",
            "description": (
                "Official announcements and course updates will be posted via the USeP Virtual Environment (UVE), email, or official class group chat. "
                "Direct communication with the instructor must be conducted strictly during official working days and hours (Monday to Friday, 8:00 AM to 5:00 PM)."
            ),
        },
    ]


@dataclass
class CourseMetadata:
    university: str = "University of Southeastern Philippines"
    college: str = "COLLEGE OF ENGINEERING"
    campus: str = "Obrero Campus"
    department: str = "Bachelor of Science in Electrical Engineering"
    address: str = "Iñigo St., Bo. Obrero, Davao City 8000"
    program_name: str = "Bachelor of Science in Electrical Engineering"
    program_code: str = "EE"
    programs: List[str] = field(default_factory=list)
    program_names: List[str] = field(default_factory=list)
    academic_unit: str = "Engineering" 
    course_code: str = "EE 211"
    course_title: str = "Electrical Circuits 1"
    credit_units: str = "3.0 Units – Lecture"
    lecture_units: float = 3.0
    lab_units: float = 0.0
    lec_lab: str = "Lecture"
    schedule: str = "MWF 08:00 AM - 09:00 AM"
    room: str = "304"
    semester_ay: str = "1st Semester, A.Y. 2026-2027"
    section: str = "EE 2A"
    sections: List[str] = field(default_factory=list)
    faculty_name: str = "Elwin Jay J. Tano"
    faculty_rank: str = ""
    program_head: str = "Charito O. Claro"
    program_heads: List[str] = field(default_factory=list)
    dean_name: str = "Joie D. Cataytay"
    transmutation_base: int = 50  # Base-50 formula: (Score/Items)*50 + 50
    passing_percentage: float = 75.0  # 75 in Base-50 (which equals 50% raw score) = 3.00
    grading_mode: str = "two_term"
    grading_system_type: str = "two_term"  # "two_term", "term_project", "lecture_lab"
    midterm_weight: float = 50.0
    finals_weight: float = 50.0
    project_weight: float = 0.0
    lecture_weight: float = 75.0
    lab_weight: float = 25.0
    iga_framework: str = "new_5_igas"  # "new_5_igas" (IGA1-IGA5) or "program_structure_6_igas" (IGA1-IGA6)
    # Syllabus Authoring & PDF Export Fields (FM-USeP-MID-01)
    version_number: str = "2026–1.0"
    version_note: str = "New"  # "New", "Minor Revision", "Major Revision", "No Revision"
    describe_revision: str = ""
    year_level: str = "Second Year"
    office: str = "College of Engineering"
    course_description: str = (
        "The course covers nodal and mesh analysis; application of network theorems in circuit analysis; analysis of "
        "circuits with controlled sources and ideal op-amps; fundamentals of capacitors and inductors; analysis of dc-driven "
        "RL, RC, and RLC circuits; sinusoidal steady-state analysis of general RLC circuits."
    )
    workload_description: str = ""
    passing_grade_conditions: str = (
        "Students shall take all assessments and examinations and must have an attendance of not less than 80% in the class. "
        "In case of lacking output or examination, a grade of INC (Incomplete) shall be given in accordance with the existing "
        "rules and regulations reflected in the student handbook. In case of incurring absences of more than 20% of the total "
        "expected number of attendances, a grade of UW (Unauthorized Withdrawal) will be reflected in the grade sheet."
    )
    prerequisites: str = "NAT SCI 2 – PHYSICS FOR ENGINEERS; MATH 121 – ENGINEERING CALCULUS 2"
    corequisites: str = "EE 211L – ELECTRICAL CIRCUITS 1 LAB"
    contact_hours: str = "3 Hours/Week (54 Hours/Semester)"
    consultation_hours: str = "Monday-Friday, 8:00 AM – 05:00 PM (excluding lunch break)"
    faculty_email: str = "ejjtano0120241110@usep.edu.ph"
    faculty_contact: str = "09262995868"
    authors: List[Dict[str, Any]] = field(default_factory=list)
    sdg_alignments: str = "7: Affordable and Clean Energy; 9: Industry, Innovation, and Infrastructure"
    prereq_coreq_table: List[Dict[str, str]] = field(default_factory=get_default_prereq_coreq_table)
    sdg_table: List[Dict[str, str]] = field(default_factory=get_default_sdg_table)
    syllabus_assessment_activities: List[Dict[str, str]] = field(default_factory=get_default_syllabus_assessment_activities)
    learning_plan_table: List[Dict[str, str]] = field(default_factory=get_default_learning_plan_table)
    references_table: List[Dict[str, str]] = field(default_factory=get_default_references_table)
    policies_table: List[Dict[str, str]] = field(default_factory=get_default_policies_table)
    course_assessment_plan: List[Dict[str, Any]] = field(default_factory=list)
    learning_plan_topics: List[str] = field(default_factory=list)
    references: str = ""
    classroom_policies: str = ""
    pgo_pi: str = ""
    pgo_pi_mappings: List[Dict[str, Any]] = field(default_factory=list)
    def __post_init__(self):
        # Clean course_code so it never contains the course title
        if self.course_code and (" - " in self.course_code or " – " in self.course_code):
            delim = " - " if " - " in self.course_code else " – "
            parts = self.course_code.split(delim, 1)
            self.course_code = parts[0].strip()
            if not self.course_title or self.course_title == "Untitled Subject":
                self.course_title = parts[1].strip()

        if self.policies_table is None:
            self.policies_table = get_default_policies_table()

        # 1. Normalize programs list & program_code
        if self.programs:
            cleaned_progs = []
            for p in self.programs:
                parts = [x.strip() for x in str(p).replace(";", ",").replace("/", ",").split(",") if x.strip()]
                for x in parts:
                    if x not in cleaned_progs:
                        cleaned_progs.append(x)
            self.programs = cleaned_progs or ["EE"]
            if len(self.programs) > 1 or (self.program_code == "EE" and self.programs != ["EE"]):
                self.program_code = ", ".join(self.programs)
        elif self.program_code:
            parts = [x.strip() for x in str(self.program_code).replace(";", ",").replace("/", ",").split(",") if x.strip()]
            self.programs = parts or ["EE"]
        else:
            self.programs = ["EE"]
            self.program_code = "EE"

        # 2. Lookup official program names if program_names is empty or out of sync
        if not self.program_names or len(self.program_names) != len(self.programs):
            try:
                from program_structures import PROGRAM_STRUCTURES_BY_CODE
                names = []
                for p in self.programs:
                    struct = PROGRAM_STRUCTURES_BY_CODE.get(p)
                    if struct and "program_name" in struct:
                        names.append(struct["program_name"])
                    else:
                        names.append(self.program_name if len(self.programs) == 1 and self.program_name else f"Bachelor of Science in {p}")
                self.program_names = names
            except Exception:
                if not self.program_names:
                    self.program_names = [self.program_name] if self.program_name else ["Bachelor of Science in Electrical Engineering"]

        # 3. Synchronize program_name
        if len(self.programs) > 1:
            self.program_name = ", ".join(self.program_names)
        elif not self.program_name and self.program_names:
            self.program_name = self.program_names[0]

        # 4. Normalize sections list & section
        if self.sections:
            cleaned_secs = []
            for s in self.sections:
                parts = [x.strip() for x in str(s).replace(";", ",").split(",") if x.strip()]
                for x in parts:
                    if x not in cleaned_secs:
                        cleaned_secs.append(x)
            self.sections = cleaned_secs or ["EE 2A"]
            if len(self.sections) > 1 or (self.section == "EE 2A" and self.sections != ["EE 2A"]):
                self.section = ", ".join(self.sections)
        elif self.section:
            parts = [x.strip() for x in str(self.section).replace(";", ",").split(",") if x.strip()]
            self.sections = parts or ["EE 2A"]
        else:
            self.sections = ["EE 2A"]
            self.section = "EE 2A"

        # 5. Normalize authors list (Multiple faculty authors)
        if not self.authors and self.faculty_name:
            self.authors = [{
                "username": "",
                "name": self.faculty_name,
                "email": self.faculty_email,
                "contact": self.faculty_contact,
                "consultation_hours": self.consultation_hours,
                "role": "Lead Author"
            }]
        elif self.authors:
            cleaned_auths = []
            seen = set()
            for a in self.authors:
                if isinstance(a, dict):
                    name = (a.get("name") or a.get("full_name") or a.get("username") or "").strip()
                    uname = (a.get("username") or "").strip()
                    key = uname.lower() if uname else name.lower()
                    if key and key not in seen:
                        seen.add(key)
                        cleaned_auths.append({
                            "username": uname,
                            "name": name,
                            "email": a.get("email") or "",
                            "contact": a.get("contact") or "",
                            "consultation_hours": a.get("consultation_hours") or "",
                            "role": a.get("role") or ("Lead Author" if not cleaned_auths else "Co-Author"),
                        })
            if cleaned_auths:
                self.authors = cleaned_auths



def get_default_cqi_indicators() -> List[CQIIndicator]:
    return [
        CQIIndicator(
            "I. Instructor-Related Factors", 1,
            "1. Subject Matter Expertise and Currency",
            "Depth of knowledge, current trends, curriculum updates.",
            "✓", "Course topics and circuit simulation examples were aligned with current engineering standards."
        ),
        CQIIndicator(
            "I. Instructor-Related Factors", 2,
            "2. Pedagogical Skills and Teaching Methodology",
            "Use of diverse strategies (Problem-based learning, active learning etc.), clarity of objectives, critical thinking stimulation.",
            "✓", "Flipped classroom, collaborative team learning, and structured problem sets were actively utilized."
        ),
        CQIIndicator(
            "I. Instructor-Related Factors", 3,
            "3. Instructional Design and Course Structure",
            "Alignment of objectives, appropriate materials, logical flow, library access.",
            "✓", "Course Learning Outcomes (CLO1 & CLO2) were constructively aligned with FA1, SA1, and SA2."
        ),
        CQIIndicator(
            "I. Instructor-Related Factors", 4,
            "4. Feedback and Assessment Practices",
            "Timely & constructive feedback, variety of assessments, clear rubrics, application opportunities.",
            "✓", "Analytic rubrics (Problem Formulation 40%, Correctness 40%, Clarity 20%) were provided and returned promptly."
        ),
        CQIIndicator(
            "I. Instructor-Related Factors", 5,
            "5. Classroom Management and Environment",
            "Engaging & disciplined environment, positive instructor-student relations, openness, rule enforcement.",
            "✓", "Conducive learning environment maintained in accordance with University policies."
        ),
        CQIIndicator(
            "I. Instructor-Related Factors", 6,
            "6. Adaptability and Responsiveness",
            "Adaptability to learning styles, responsiveness to needs, adjustments based on feedback, tech integration.",
            "✓", "Consultation hours and virtual environment (UVE) resources were made accessible to all learners."
        ),
        CQIIndicator(
            "II. Student-Related Factors", 1,
            "1. Prior Academic Preparation",
            "Performance in prerequisites, aptitude in Math/Science, relevant prior knowledge.",
            "✗", "Several students needed refresher drills on solving systems of linear and differential equations (Math 121)."
        ),
        CQIIndicator(
            "II. Student-Related Factors", 2,
            "2. Motivation and Self-Efficacy",
            "Student interest, effort, belief in success, perceived value, self-regulation.",
            "✓", "Students demonstrated high interest during collaborative circuit analysis and simulation activities."
        ),
        CQIIndicator(
            "II. Student-Related Factors", 3,
            "3. Engagement and Participation",
            "Active participation (discussions, activities), time on coursework, engagement with materials, attendance, online forums.",
            "✓", "High attendance and active participation in formative group activities (FA1)."
        ),
        CQIIndicator(
            "II. Student-Related Factors", 4,
            "4. Study Skills and Habits",
            "Note-taking, test-taking, time management, responsibility (reading, preparation).",
            "✗", "Independent problem-solving practice outside class hours needs reinforcement before summative exams."
        ),
        CQIIndicator(
            "II. Student-Related Factors", 5,
            "5. Learning Styles and Preferences",
            "Preference for visual/auditory/kinesthetic, adaptability to approaches.",
            "✓", "Visual circuit schematics and interactive simulations supported diverse learner preferences."
        ),
        CQIIndicator(
            "III. Course Design and Resources Factors", 1,
            "1. Curriculum Relevance and Alignment",
            "Relevance to industry, alignment with PEOs/SOs, interdisciplinary integration.",
            "✓", "Directly aligned with PGO a (a.1) and PGO e (e.2) as well as SDG 7 and SDG 9."
        ),
        CQIIndicator(
            "III. Course Design and Resources Factors", 2,
            "2. Availability and Quality of Learning Resources",
            "Access to materials (textbooks, online), lab facilities/equipment, software/simulation tools.",
            "✓", "Primary references (Alexander & Sadiku, Hayt) and circuit simulation tools were readily available."
        ),
        CQIIndicator(
            "III. Course Design and Resources Factors", 3,
            "3. Class Size and Structure",
            "Impact of class size on interaction, frequency/duration of lectures/tutorials.",
            "✓", "3 contact hours per week (54 hours total) allowed structured lecture and group problem-solving."
        ),
        CQIIndicator(
            "III. Course Design and Resources Factors", 4,
            "4. Technology Integration",
            "Effective use of EdTech (LMS, simulations, virtual labs), internet reliability, hardware/platform quality.",
            "✓", "Circuit simulation software was integrated into FA1 to verify Thevenin/Norton and RLC responses."
        ),
        CQIIndicator(
            "III. Course Design and Resources Factors", 5,
            "5. Course Load and Difficulty",
            "Appropriateness of workload, perceived difficulty relative to student preparation.",
            "✓", "4 summative quizzes, 2 term exams, and formative group activities provided balanced assessment."
        ),
        CQIIndicator(
            "IV. Institutional and External Factors", 1,
            "1. Institutional Support",
            "Faculty development, tech support, student services, library resources.",
            "✓", "Adequate library and institutional LMS support provided."
        ),
        CQIIndicator(
            "IV. Institutional and External Factors", 2,
            "2. Curriculum Design and Program Quality",
            "Overall curriculum coherence, theory/practice integration, interdisciplinary skills, program responsiveness.",
            "✓", "Curriculum sequence effectively links Calculus/Physics prerequisites to Electrical Circuits 1."
        ),
        CQIIndicator(
            "IV. Institutional and External Factors", 3,
            "3. Socioeconomic Factors",
            "Impact of socioeconomic status on achievement and resource access.",
            "✓", "Open-source / accessible simulation tools and digital handouts ensured equitable access."
        ),
        CQIIndicator(
            "IV. Institutional and External Factors", 4,
            "4. External Context/Unforeseen Circumstances",
            "Impact of global crises, rapid industry changes on curriculum.",
            "✓", "Flexible asynchronous/online contingency provisions were in place per syllabus guidelines."
        ),
    ]


@dataclass
class SyllabusBlueprint:
    metadata: CourseMetadata = field(default_factory=CourseMetadata)
    terms: List[TermConfig] = field(default_factory=lambda: [
        TermConfig(term_name="Midterm", weight_pct=50.0),
        TermConfig(term_name="Finals", weight_pct=50.0),
    ])
    course_outcomes: List[CourseOutcome] = field(default_factory=list)
    categories: List[AssessmentCategory] = field(default_factory=list)
    students: List[StudentRecord] = field(default_factory=list)
    cqi_plan: CQIPlan = field(default_factory=lambda: CQIPlan(indicators=get_default_cqi_indicators()))
    parser_notes: List[str] = field(default_factory=list)
    raw_text_preview: str = ""
    # Syllabus rubrics built in the Rubric Builder. Each rubric is a dict:
    # {rubric_id, title, used_for, clo_ids:[...], levels:[{label, points}],
    #  criteria:[{name, weight_pct, descriptors:[text per level]}], notes}
    rubrics: List[Dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SyllabusBlueprint":
        meta_data = data.get("metadata", {})
        metadata = CourseMetadata(**{k: v for k, v in meta_data.items() if k in CourseMetadata.__dataclass_fields__})

        terms = [
            TermConfig(**{k: v for k, v in t.items() if k in TermConfig.__dataclass_fields__})
            for t in data.get("terms", [])
        ]
        if not terms:
            terms = [
                TermConfig(term_name="Midterm", weight_pct=50.0),
                TermConfig(term_name="Finals", weight_pct=50.0),
            ]

        course_outcomes = []
        for idx, co in enumerate(data.get("course_outcomes") or [], 1):
            if not isinstance(co, dict):
                continue
            co_dict = dict(co)
            if "co_id" not in co_dict and "code" in co_dict:
                co_dict["co_id"] = co_dict["code"]
            co_dict.setdefault("co_id", f"CLO{idx}")
            co_dict.setdefault("description", "")
            filtered = {k: v for k, v in co_dict.items() if k in CourseOutcome.__dataclass_fields__}
            if filtered.get("co_id"):
                course_outcomes.append(CourseOutcome(**filtered))

        categories = []
        for c_idx, cat in enumerate(data.get("categories") or [], 1):
            if not isinstance(cat, dict):
                continue
            items = []
            for i_idx, it in enumerate(cat.get("items") or [], 1):
                if not isinstance(it, dict):
                    continue
                it_clean = {k: v for k, v in it.items() if k in AssessmentItem.__dataclass_fields__}
                it_clean.setdefault("item_id", f"ITEM_{c_idx}_{i_idx}")
                it_clean.setdefault("name", it_clean["item_id"])
                it_clean["date"] = str(it_clean.get("date") or "").strip()
                items.append(AssessmentItem(**it_clean))
            cat_filtered = {k: v for k, v in cat.items() if k in AssessmentCategory.__dataclass_fields__ and k != "items"}
            cat_filtered.setdefault("category_id", f"CAT_{c_idx}")
            cat_filtered.setdefault("term", "Midterm")
            categories.append(AssessmentCategory(**cat_filtered, items=items))

        students = []
        for st in (data.get("students") or []):
            if not isinstance(st, dict):
                continue
            st_dict = {k: v for k, v in st.items() if k in StudentRecord.__dataclass_fields__}
            if not st_dict.get("student_id"):
                continue
            if not st_dict.get("last_name"):
                name = st.get("name") or st.get("full_name") or ""
                parts = [p.strip() for p in str(name).split(",", 1)]
                st_dict["last_name"] = parts[0] if parts and parts[0] else "Student"
                if len(parts) > 1:
                    st_dict["first_name"] = parts[1]
                elif not st_dict.get("first_name"):
                    st_dict["first_name"] = ""
            if "first_name" not in st_dict or st_dict["first_name"] is None:
                st_dict["first_name"] = ""
            if not isinstance(st_dict.get("scores"), dict):
                st_dict["scores"] = {}
            if not isinstance(st_dict.get("clo_scores"), dict):
                st_dict["clo_scores"] = {}
            raw_rem = st.get("remarks") if st.get("remarks") is not None else st.get("remark")
            st_dict["remarks"] = str(raw_rem).strip() if raw_rem is not None else ""
            st_dict["grade_status"] = normalize_student_special_status(st)
            students.append(StudentRecord(**st_dict))

        cqi_raw = data.get("cqi_plan", {})
        if isinstance(cqi_raw, dict) and cqi_raw:
            inds = []
            for idx, ind in enumerate(cqi_raw.get("indicators") or [], 1):
                if not isinstance(ind, dict):
                    continue
                ind_clean = {k: v for k, v in ind.items() if k in CQIIndicator.__dataclass_fields__}
                ind_clean.setdefault("number", idx)
                ind_clean.setdefault("category", "")
                ind_clean.setdefault("title", "")
                ind_clean.setdefault("subtitle", "")
                inds.append(CQIIndicator(**ind_clean))
            if not inds:
                inds = get_default_cqi_indicators()
            cqi_plan = CQIPlan(
                date_of_evaluation=cqi_raw.get("date_of_evaluation", "October 2026"),
                indicators=inds,
                key_strengths=cqi_raw.get("key_strengths", CQIPlan.key_strengths),
                areas_for_improvement=cqi_raw.get("areas_for_improvement", CQIPlan.areas_for_improvement),
                action_plan=cqi_raw.get("action_plan", CQIPlan.action_plan),
            )
        else:
            cqi_plan = CQIPlan(indicators=get_default_cqi_indicators())

        return cls(
            metadata=metadata,
            terms=terms,
            course_outcomes=course_outcomes,
            categories=categories,
            students=students,
            cqi_plan=cqi_plan,
            parser_notes=data.get("parser_notes", []),
            raw_text_preview=data.get("raw_text_preview", ""),
            rubrics=[r for r in (data.get("rubrics") or []) if isinstance(r, dict)],
        )


def build_transmutation_table(passing_pct: float = 75.0) -> List[Dict]:
    """
    Returns the official USeP Base-50 Grade Equivalence Table (matching EE 211.pdf & Math 211.xlsm)
    when passing_pct == 75 (or custom cutoffs if adjusted by faculty).
    < 75 = 5.00 | 75-76 = 3.00 | 77-79 = 2.75 | 80-82 = 2.50 | 83-85 = 2.25
    86-88 = 2.00 | 89-91 = 1.75 | 92-94 = 1.50 | 95-97 = 1.25 | 98-100 = 1.00
    """
    passing_pct = float(passing_pct or 75.0)
    if abs(passing_pct - 75.0) < 0.5:
        return [
            {"min_pct": 0.0, "max_pct": 49.99, "grade": "UW", "remarks": "FAILED"},
            {"min_pct": 50.0, "max_pct": 74.99, "grade": 5.00, "remarks": "FAILED"},
            {"min_pct": 75.0, "max_pct": 76.99, "grade": 3.00, "remarks": "PASSED"},
            {"min_pct": 77.0, "max_pct": 79.99, "grade": 2.75, "remarks": "PASSED"},
            {"min_pct": 80.0, "max_pct": 82.99, "grade": 2.50, "remarks": "PASSED"},
            {"min_pct": 83.0, "max_pct": 85.99, "grade": 2.25, "remarks": "PASSED"},
            {"min_pct": 86.0, "max_pct": 88.99, "grade": 2.00, "remarks": "PASSED"},
            {"min_pct": 89.0, "max_pct": 91.99, "grade": 1.75, "remarks": "PASSED"},
            {"min_pct": 92.0, "max_pct": 94.99, "grade": 1.50, "remarks": "PASSED"},
            {"min_pct": 95.0, "max_pct": 97.99, "grade": 1.25, "remarks": "PASSED"},
            {"min_pct": 98.0, "max_pct": 100.00, "grade": 1.00, "remarks": "PASSED"},
        ]

    span = 100.0 - passing_pct
    grades = [3.00, 2.75, 2.50, 2.25, 2.00, 1.75, 1.50, 1.25, 1.00]
    step = span / len(grades)
    table = [
        {"min_pct": 0.0, "max_pct": 49.99, "grade": "UW", "remarks": "FAILED"},
        {"min_pct": 50.0, "max_pct": round(passing_pct - 0.01, 2), "grade": 5.00, "remarks": "FAILED"},
    ]
    for i, g in enumerate(grades):
        low = round(passing_pct + i * step, 2) if i > 0 else round(passing_pct, 2)
        high = round(passing_pct + (i + 1) * step - 0.01, 2) if i < len(grades) - 1 else 100.00
        table.append({"min_pct": low, "max_pct": high, "grade": g, "remarks": "PASSED"})
    return table


def round_afg_half_up(afg: float) -> int:
    """Rounds an AFG value to an integer using exact half-up rounding."""
    return int(
        Decimal(str(round(float(afg or 0.0), 6))).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def transmute_from_afg(
    afg: float,
    ttable: Optional[List[Dict]] = None,
    passing_pct: float = 75.0,
) -> Tuple[int, str, bool]:
    """
    Computes AFG (Final, Rounded) via half-up rounding and derives the USeP
    transmuted grade and pass/fail status from the rounded integer AFG.
    """
    afg_rounded = round_afg_half_up(afg)
    table = ttable if ttable is not None else build_transmutation_table(passing_pct)
    final_gp = "5.00"
    for r in table:
        if float(r["min_pct"]) <= afg_rounded <= float(r["max_pct"]):
            g = r["grade"]
            final_gp = f"{g:.2f}" if isinstance(g, (int, float)) else str(g)
            break
    if afg_rounded >= 98:
        final_gp = "1.00"
    elif afg_rounded < 50:
        final_gp = "UW"
    passed = (final_gp != "UW") and (afg_rounded >= round_afg_half_up(passing_pct))
    return afg_rounded, final_gp, passed


def compute_afg_from_components(
    term_scores: Dict[str, Dict[str, float]],
    cats_data: List[Dict[str, Any]],
    meta: Dict[str, Any],
) -> Tuple[float, float, float]:
    """
    Computes exact (mg_exact, fg_exact, afg_exact) from per-term weighted score totals
    and per-category grades respecting the course's grading_system_type and weights.
    """
    grading_type = str(meta.get("grading_system_type") or "two_term").lower()
    mid_wt = float(meta.get("midterm_weight") if meta.get("midterm_weight") is not None else 50.0)
    fin_wt = float(meta.get("finals_weight") if meta.get("finals_weight") is not None else 50.0)
    prj_wt = float(meta.get("project_weight") if meta.get("project_weight") is not None else 0.0)
    lec_wt = float(meta.get("lecture_weight") if meta.get("lecture_weight") is not None else 75.0)
    lab_wt = float(meta.get("lab_weight") if meta.get("lab_weight") is not None else 25.0)

    mid_bucket = term_scores.get("Midterm") or {}
    fin_bucket = term_scores.get("Finals") or {}
    mg_ratio = (mid_bucket["earned_wt"] / mid_bucket["total_wt"]) if mid_bucket.get("total_wt", 0.0) > 0 else 0.5
    fg_ratio = (fin_bucket["earned_wt"] / fin_bucket["total_wt"]) if fin_bucket.get("total_wt", 0.0) > 0 else 0.5
    mg_exact = mg_ratio * 50.0 + 50.0
    fg_exact = fg_ratio * 50.0 + 50.0

    def _cat_grade(c: Dict[str, Any]) -> float:
        if "_exact_grade" in c:
            return float(c["_exact_grade"])
        return float(c.get("assessment_grade", 50.0))

    standalone_maj_cats = [
        c for c in cats_data
        if c.get("term") == "Major Assessment"
        or (c.get("is_major_assessment") and c.get("term") not in ("Midterm", "Finals"))
    ]
    maj_weighted_sum = sum(_cat_grade(c) * float(c.get("weight_pct", 0.0) or 0.0) for c in standalone_maj_cats)
    standalone_maj_total_wt = sum(float(c.get("weight_pct", 0.0) or 0.0) for c in standalone_maj_cats)
    maj_grade_exact = (
        (maj_weighted_sum / standalone_maj_total_wt)
        if standalone_maj_total_wt > 0
        else ((mg_exact + fg_exact) / 2.0)
    )

    if grading_type == "term_project":
        effective_prj_wt = standalone_maj_total_wt if standalone_maj_total_wt > 0 else prj_wt
        maj_contrib = maj_weighted_sum if standalone_maj_total_wt > 0 else (maj_grade_exact * effective_prj_wt)
        tot_wt = (mid_wt + fin_wt + effective_prj_wt) or 100.0
        afg_exact = ((mg_exact * mid_wt) + (fg_exact * fin_wt) + maj_contrib) / tot_wt
    elif grading_type == "lecture_major":
        lec_cats = [
            c for c in cats_data
            if c.get("term") != "Major Assessment"
            and not (c.get("is_major_assessment") and c.get("term") not in ("Midterm", "Finals"))
            and c.get("assessment_type") == "SA"
        ]
        lec_den = sum((c.get("weight_pct", 1.0) or 1.0) for c in lec_cats)
        lec_grade_exact = (
            sum(_cat_grade(c) * (c.get("weight_pct", 1.0) or 1.0) for c in lec_cats) / lec_den
            if lec_cats and lec_den > 0
            else ((mg_exact + fg_exact) / 2.0)
        )
        effective_prj_wt = standalone_maj_total_wt if standalone_maj_total_wt > 0 else prj_wt
        maj_contrib = maj_weighted_sum if standalone_maj_total_wt > 0 else (maj_grade_exact * effective_prj_wt)
        tot_wt = (lec_wt + effective_prj_wt) or 100.0
        afg_exact = ((lec_grade_exact * lec_wt) + maj_contrib) / tot_wt
    elif grading_type == "lecture_lab":
        lec_cats = [
            c for c in cats_data
            if (c.get("lec_lab") or "lecture").lower() != "laboratory"
            and c.get("assessment_type") == "SA"
            and c.get("term") != "Major Assessment"
        ]
        lab_cats = [
            c for c in cats_data
            if (c.get("lec_lab") or "").lower() == "laboratory"
            and c.get("assessment_type") == "SA"
            and c.get("term") != "Major Assessment"
        ]
        lec_den = sum((c.get("weight_pct", 1.0) or 1.0) for c in lec_cats)
        lab_den = sum((c.get("weight_pct", 1.0) or 1.0) for c in lab_cats)
        lec_grade_exact = (
            sum(_cat_grade(c) * (c.get("weight_pct", 1.0) or 1.0) for c in lec_cats) / lec_den
            if lec_cats and lec_den > 0
            else ((mg_exact + fg_exact) / 2.0)
        )
        lab_grade_exact = (
            sum(_cat_grade(c) * (c.get("weight_pct", 1.0) or 1.0) for c in lab_cats) / lab_den
            if lab_cats and lab_den > 0
            else ((mg_exact + fg_exact) / 2.0)
        )
        maj_contrib = maj_weighted_sum if standalone_maj_total_wt > 0 else 0.0
        tot_wt = (lec_wt + lab_wt + standalone_maj_total_wt) or 100.0
        afg_exact = ((lec_grade_exact * lec_wt) + (lab_grade_exact * lab_wt) + maj_contrib) / tot_wt
    else:
        if standalone_maj_total_wt > 0:
            term_share = max(0.0, 100.0 - standalone_maj_total_wt)
            term_avg = ((mg_exact * mid_wt) + (fg_exact * fin_wt)) / ((mid_wt + fin_wt) or 100.0)
            afg_exact = ((term_avg * term_share) + maj_weighted_sum) / ((term_share + standalone_maj_total_wt) or 100.0)
        else:
            tot_wt = (mid_wt + fin_wt) or 100.0
            afg_exact = ((mg_exact * mid_wt) + (fg_exact * fin_wt)) / tot_wt

    return mg_exact, fg_exact, afg_exact


_SPECIAL_INC_RE = re.compile(r"^(?:INC|INCOMPLETE)(?:\b|[\s:\-\(\)/\.])", re.IGNORECASE)
_SPECIAL_DRP_RE = re.compile(r"^(?:DRP|DROPPED|DROP)(?:\b|[\s:\-\(\)/\.])", re.IGNORECASE)


def normalize_student_special_status(st: Optional[Dict[str, Any]]) -> str:
    """
    Inspects student special-status fields (`grade_status`, `status`, `remarks`,
    `remark`, `transmuted_grade`) case-insensitively and returns `"INC"`,
    `"DRP"`, or `""`.
    """
    if not isinstance(st, dict):
        return ""
    for key in ("grade_status", "status", "remarks", "remark", "transmuted_grade"):
        raw = st.get(key)
        if raw is None:
            continue
        val = str(raw).strip().upper()
        if not val:
            continue
        if val in ("INC", "INC.", "INCOMPLETE") or _SPECIAL_INC_RE.match(val):
            return "INC"
        if val in ("DRP", "DRP.", "DROP", "DROPPED") or _SPECIAL_DRP_RE.match(val):
            return "DRP"
    return ""


def compute_student_afg_fields(
    st: Dict[str, Any],
    categories: List[Dict[str, Any]],
    meta: Dict[str, Any],
    ttable: Optional[List[Dict]] = None,
) -> Dict[str, Any]:
    """
    Computes AFG (exact & 2-decimal display), AFG (Final, Rounded), transmuted grade,
    passing status, and outcome classification (`passed`, `failed`, `incomplete`,
    `dropped`) directly from a student record, categories, and course metadata.
    """
    st_scores = st.get("scores") or {}
    st_clo_scores = st.get("clo_scores") or st_scores
    grading_type = str(meta.get("grading_system_type") or "two_term").lower()
    passing_pct = float(meta.get("passing_percentage") or 75.0)
    table = ttable if ttable is not None else build_transmutation_table(passing_pct)

    term_scores: Dict[str, Dict[str, float]] = {
        "Midterm": {"earned_wt": 0.0, "total_wt": 0.0},
        "Finals": {"earned_wt": 0.0, "total_wt": 0.0},
        "Major Assessment": {"earned_wt": 0.0, "total_wt": 0.0},
    }
    cats_data: List[Dict[str, Any]] = []

    for cat in (categories or []):
        if not isinstance(cat, dict):
            continue
        term = cat.get("term", "Midterm")
        if term not in term_scores:
            term_scores[term] = {"earned_wt": 0.0, "total_wt": 0.0}
        a_type = (cat.get("assessment_type") or "SA").upper()
        cat_wt = float(cat.get("weight_pct") or 0.0)
        is_summative = (a_type in ("SA", "SUMMATIVE") or (a_type not in ("FA", "FORMATIVE") and cat_wt > 0))
        items = cat.get("items") or []
        n_items = max(1, len(items))
        def_item_wt = cat_wt / n_items if is_summative else 0.0

        cat_weighted_ratio_sum = 0.0
        cat_weight_sum = 0.0

        for it in items:
            if not isinstance(it, dict):
                continue
            item_id = it.get("item_id", "")
            pts_map = it.get("clo_points") or {}
            raw_clos = it.get("co_id") or it.get("aligned_clos") or []
            if isinstance(raw_clos, str):
                aligned_clos = [
                    p.split(":")[0].strip().upper()
                    for p in re.split(r"[,;/]+", raw_clos)
                    if p.strip()
                ]
            else:
                aligned_clos = [str(c).strip().upper() for c in raw_clos if str(c).strip()]

            it_wt = float(it.get("weight_pct") or 0.0) if is_summative else 0.0
            if it_wt <= 0 and is_summative:
                it_wt = def_item_wt

            tot_max = sum(float(pts_map.get(c, 0.0)) for c in aligned_clos) if pts_map else float(it.get("max_score") or 30.0)
            if tot_max <= 0:
                tot_max = float(it.get("max_score") or 30.0)

            st_raw = 0.0
            has_clo_entry = False
            for c in aligned_clos:
                c_key = f"{item_id}__{c}"
                val = st_clo_scores.get(c_key)
                if val is None or str(val).strip() == "":
                    val = st_scores.get(c_key)
                if val is None or str(val).strip() == "":
                    m_num = re.search(r"(\d+)$", c)
                    if m_num:
                        leg_key = f"{item_id}_{m_num.group(1)}"
                        val = st_clo_scores.get(leg_key)
                        if val is None or str(val).strip() == "":
                            val = st_scores.get(leg_key)
                if val is not None and str(val).strip() != "":
                    st_raw += float(val or 0.0)
                    has_clo_entry = True

            if not has_clo_entry and item_id in st_scores and st_scores[item_id] is not None and str(st_scores[item_id]).strip() != "":
                st_raw = float(st_scores[item_id] or 0.0)

            if is_summative and tot_max > 0:
                is_standalone_project = (term == "Major Assessment" or (cat.get("major_scope") == "independent" and cat.get("is_major_assessment")))
                is_separate_project = (grading_type in ("term_project", "lecture_major") and is_standalone_project)
                if not is_separate_project:
                    term_scores[term]["earned_wt"] += (st_raw / tot_max) * it_wt
                    term_scores[term]["total_wt"] += it_wt

            eff_w = it_wt if it_wt > 0 else 1.0
            if tot_max > 0:
                cat_weighted_ratio_sum += (st_raw / tot_max) * eff_w
                cat_weight_sum += eff_w

        cat_grade_exact = ((cat_weighted_ratio_sum / cat_weight_sum) * 50.0 + 50.0) if cat_weight_sum > 0 else 50.0
        cats_data.append({
            "term": term,
            "assessment_type": "SA" if is_summative else "FA",
            "lec_lab": cat.get("lec_lab") or "Lecture",
            "weight_pct": cat_wt,
            "is_major_assessment": bool(cat.get("is_major_assessment")),
            "_exact_grade": cat_grade_exact,
            "assessment_grade": round(cat_grade_exact, 2),
        })

    mg_exact, fg_exact, afg_exact = compute_afg_from_components(term_scores, cats_data, meta)
    afg_rounded, transmuted_grade, passed = transmute_from_afg(afg_exact, ttable=table, passing_pct=passing_pct)
    special_status = normalize_student_special_status(st)
    if special_status in ("INC", "DRP"):
        transmuted_grade = special_status
        grade_status = special_status
        passed = False
        outcome_category = "incomplete" if special_status == "INC" else "dropped"
    else:
        existing_gs = str((st.get("grade_status") if isinstance(st, dict) else "") or "").strip()
        grade_status = existing_gs if existing_gs in ("INC", "DRP") else ""
        outcome_category = "passed" if passed else "failed"
    return {
        "midterm_grade": round(mg_exact, 2),
        "finals_grade": round(fg_exact, 2),
        "afg_exact": afg_exact,
        "afg": round(afg_exact, 2),
        "afg_rounded": afg_rounded,
        "transmuted_grade": transmuted_grade,
        "grade_status": grade_status,
        "passed": passed,
        "outcome_category": outcome_category,
    }
