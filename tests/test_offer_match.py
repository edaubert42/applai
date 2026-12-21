from applai.watch.match.offer import same_company_and_role, same_offer

JOBTEASER_ID = "0b1c2d3e-0000-4000-8000-000000000001"
JOBTEASER_APPLAI = f"https://www.jobteaser.com/fr/job-offers/{JOBTEASER_ID}-nordlys-stage-data"
JOBTEASER_NOTION = f"https://ecole-exemple.jobteaser.com/fr/job-offers/{JOBTEASER_ID}-nordlys-stage"
WORKDAY = "https://exemple.wd3.myworkdayjobs.com"


def test_same_offer_is_one_linkedin_job_whatever_the_path_and_not_another_job_id():
    comm = "https://www.linkedin.com/comm/jobs/view/4100000001/"
    plain = "https://www.linkedin.com/jobs/view/4100000001/"

    assert same_offer(comm, plain) and same_offer(plain, comm)
    assert not same_offer(comm, plain.replace("4100000001", "4100000002"))


def test_same_offer_is_one_jobteaser_offer_whatever_the_subdomain_and_not_another_uuid():
    other = JOBTEASER_NOTION.replace("0b1c2d3e", "0b1c2d3f")

    assert same_offer(JOBTEASER_APPLAI, JOBTEASER_NOTION)
    assert not same_offer(JOBTEASER_APPLAI, other)


def test_same_offer_is_one_workday_offer_whatever_the_locale_site_place_or_apply_suffix():
    one = f"{WORKDAY}/de-DE/Exemple_Careers/job/STG---DATA-ENGINEER_REQ-100"
    other = f"{WORKDAY}/en-US/exemple_careers/job/Paris/STG---DATA-ENGINEER_REQ-100/apply"
    numbered = f"{WORKDAY}/fr-FR/Careers/job/Lyon/Data-Analyst_R0012345/applyManually"

    assert same_offer(one, other) and same_offer(other, one)
    assert same_offer(numbered, f"{WORKDAY}/en-US/Careers/job/Data-Analyst_R0012345")


def test_same_offer_is_not_one_workday_offer_on_another_host_or_with_another_requisition():
    one = f"{WORKDAY}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-100"

    assert not same_offer(one, f"{WORKDAY}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-101")
    assert not same_offer(one, f"{WORKDAY}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-1000")
    assert not same_offer(one, one.replace("exemple.wd3", "autre.wd3"))
    assert not same_offer(one, one.replace("wd3", "wd5"))


def test_a_company_and_role_with_a_client_in_parentheses_are_those_of_the_client():
    assert same_company_and_role(
        "Nordwind Conseil (client : Brightlake)", "Data Engineer", "Brightlake", "Data Engineer"
    )
    assert not same_company_and_role(
        "Nordwind Conseil (client : Brightlake)", "Data Engineer", "Brightlake", "Product Manager"
    )
