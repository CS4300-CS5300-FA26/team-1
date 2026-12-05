Feature: D-9 Log a completed workout
  As a returning user, I want to log sets and reps for a finished workout,
  so that my next plan adjusts to my progress.

  Scenario: Log a workout
    Given I am a lifter on today's workout
    When I log today's workout, enter sets and reps for each exercise and tap Finish
    Then the workout appears as completed in my history with the values I entered

  Scenario: Next plan reflects progress
    Given I completed all prescribed reps for an exercise last week
    When I open this week's plan
    Then that exercise shows a level-up suggestion with more weight

  Scenario: External services down
    Given I am a lifter on today's workout
    And the AI trainer and Spotify are unavailable
    When I log today's workout, enter sets and reps for each exercise and tap Finish
    Then the workout appears as completed in my history with the values I entered

  Scenario: Start from a template and keep last time's weights
    Given I am a lifter who logged a Push Day last week with a 135 lb bench press
    When I start a workout from the Push Day template
    Then the workout lists every Push Day exercise
    And my bench press sets start at 135 lb

  Scenario: Cancel a workout in progress
    Given I am a lifter with a workout in progress
    When I tap Cancel workout
    Then I am asked to make sure before anything is discarded
    When I confirm that I want to discard it
    Then the workout is gone and nothing from it is in my history

  Scenario: My workouts are private
    Given another user has logged a workout
    And I am a lifter on today's workout
    When I open my workout history
    Then I don't see the other user's workout
    And I can't open it by its address
