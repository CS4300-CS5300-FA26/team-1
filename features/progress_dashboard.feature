Feature: D-10 Progress dashboard
  As a beginner, I want a simple dashboard of my consistency and training volume,
  so that I can see improvement without being overwhelmed.

  Scenario: Dashboard with history
    Given I completed 3 of 4 planned workouts this week
    And I logged workouts in earlier weeks
    When I open Progress
    Then I see "3 of 4 workouts completed" for this week
    And a weekly volume chart for my logged weeks

  Scenario: No history
    Given I have not logged any workouts
    When I open Progress
    Then I see a prompt to complete my first workout

  Scenario: The dashboard leads to the rest of FitPro
    Given I have not logged any workouts
    When I open Progress
    Then I see a card for each main feature: workouts, this week's plan, meal plan, grocery list, nutrition, and profile
