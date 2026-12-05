Feature: D-2 Onboarding questionnaire
  As a fitness beginner, I want to enter my goals, baseline metrics, weekly food budget,
  and available equipment during onboarding, so that my plan fits my body, budget, and gear.

  Scenario: Complete onboarding
    Given I am logged in and have not completed onboarding
    When I answer each question in turn: goal, height and weight, experience level, equipment, then food budget and meals
    And I finish from the review screen
    Then I see a profile summary showing those values
    And I am taken to my dashboard

  Scenario: Missing required answer
    Given I am on the onboarding questionnaire
    When I reach the food question and continue without a weekly food budget
    Then I see a message that the budget is required
    And my other answers are still filled in

  Scenario: Returning user skips onboarding
    Given I have already completed onboarding
    When I log in
    Then I am taken straight to my dashboard

  Scenario: Change my answers from my profile
    Given I have already completed onboarding and I am logged in
    When I change my weekly food budget to 60 in my profile settings
    Then my profile shows the new budget

  Scenario: Redo onboarding from my profile
    Given I have already completed onboarding and I am logged in
    When I choose to redo onboarding from my profile
    Then I start again at the first question with no answers filled in
    And my saved settings stay in place until I finish
